// Pitchline live monitor: your mic straight to your headphones with almost no delay, plus a little reverb.
//
// Chromium's microphone path (getUserMedia → Web Audio) adds 20–40 ms, too late to hear your own voice
// comfortably, so Pitchline runs this small CoreAudio helper for "hear yourself" through the Mac's headphone
// jack. It opens the mic and the output with tiny IO buffers (16 frames by default, 32/64 if it stutters). Different devices (a USB
// mic and the Mac's jack) each get an AUHAL unit, joined by a lock-free ring buffer that is kept nearly empty.
// Their clocks drift apart slowly, so a sample is dropped or repeated whenever the fill leaves its band, spread
// over 64 samples so it can't click. Different sample rates are bridged by linear interpolation; device sample
// rates are never changed. One device (input and output on the same box) uses one AUHAL and no ring.
//
// Output path: level → reverb (Freeverb-style, 20 ms pre-delay) → limiter. Everything the IO callbacks touch is
// preallocated plain memory reached through a raw pointer: no allocation, locks or reference counting there.
//
// It refuses to play into the Mac's built-in speakers (a live mic into speakers howls), and stops if the
// headphones are unplugged while it runs.
//
// Control: JSON lines on stdin, JSON lines on stdout: list, start, set, stop, status, estimate. Exits on EOF.
// `--selftest` checks the ring buffer, drift handling, resampler, reverb and limiter offline (no audio devices).

import AudioToolbox
import CoreAudio
import Foundation
import Synchronization

// ---- constants the IO callbacks use (computed, so there is no lazy global initialisation on an IO thread) ----

var A_W: Int { 0 }          // ring: samples written (input thread)
var A_R: Int { 1 }          // ring: samples consumed (output thread)
var A_UNDER: Int { 2 }      // output ran dry
var A_OVER: Int { 3 }       // ring full, input dropped
var A_DROP: Int { 4 }       // drift corrections: a sample dropped
var A_DUP: Int { 5 }        //                    a sample repeated
var A_RESYNC: Int { 6 }     // fill jumped back to target after a stall
var A_FILLSUM: Int { 7 }    // sum of the fill after each read (1/16 samples), for the latency estimate
var A_FILLN: Int { 8 }
var A_INERR: Int { 9 }      // AudioUnitRender failures on the input
var A_PEAK: Int { 10 }      // input peak since the last status (×1e6)
var A_LIMIT: Int { 11 }     // samples the limiter pulled down
var A_COUNT: Int { 12 }
var C_LEVEL: Int { 0 }      // controls, Float bit patterns
var C_ECHO: Int { 1 }
var C_MUTE: Int { 2 }
var C_COUNT: Int { 3 }
var MAX_FRAMES: Int { 4096 }  // biggest IO slice handled (bigger ones play silence)
var RING: Int { 1 << 14 }     // ring capacity, input samples (~340 ms at 48 kHz)
var FADE: Int { 64 }          // fade-in after (re)starting, samples
var SLEW: Double { 1.0 / 64 } // a dropped/repeated sample is spread over 64 output samples
var LIMIT: Float { 0.6 }      // limiter ceiling (−4.4 dBFS): the loudest it can ever play

// ---- reverb: Freeverb (Jezar, public domain) with mono in, stereo out, pre-delay and a high-passed send ----

struct Reverb {
    var buf: UnsafeMutablePointer<Float>      // all 24 delay lines: combs L 0-7, combs R 8-15, allpass L 16-19, R 20-23
    var len: UnsafeMutablePointer<Int>
    var off: UnsafeMutablePointer<Int>
    var pos: UnsafeMutablePointer<Int>
    var store: UnsafeMutablePointer<Float>    // comb damping filters
    var pre: UnsafeMutablePointer<Float>
    var preLen: Int
    var prePos = 0
    var feedback: Float, damp1: Float, damp2: Float
    var hpA: Float, hpX: Float = 0, hpY: Float = 0
    var total: Int

    init(rate: Double, room: Float = 0.62, damp: Float = 0.5, preDelay: Double = 0.020) {
        let combs = [1116, 1188, 1277, 1356, 1422, 1491, 1557, 1617], allpasses = [556, 441, 341, 225], spread = 23
        let scale = rate / 44100
        let lens = (combs + combs.map { $0 + spread } + allpasses + allpasses.map { $0 + spread })
            .map { max(1, Int(Double($0) * scale)) }
        total = lens.reduce(0, +)
        buf = .allocate(capacity: total)
        buf.initialize(repeating: 0, count: total)
        len = .allocate(capacity: 24)
        off = .allocate(capacity: 24)
        pos = .allocate(capacity: 24)
        var o = 0
        for k in 0..<24 { len[k] = lens[k]; off[k] = o; pos[k] = 0; o += lens[k] }
        store = .allocate(capacity: 16)
        store.initialize(repeating: 0, count: 16)
        preLen = max(1, Int(preDelay * rate))
        pre = .allocate(capacity: preLen)
        pre.initialize(repeating: 0, count: preLen)
        feedback = room * 0.28 + 0.7
        damp1 = damp * 0.4
        damp2 = 1 - damp * 0.4
        let rc = 1 / (2 * Double.pi * 150), dt = 1 / rate   // keep the low end out of the tail
        hpA = Float(rc / (rc + dt))
    }

    func free() {
        buf.deallocate(); len.deallocate(); off.deallocate(); pos.deallocate(); store.deallocate(); pre.deallocate()
    }

    mutating func reset() {
        for i in 0..<total { buf[i] = 0 }
        for i in 0..<16 { store[i] = 0 }
        for i in 0..<preLen { pre[i] = 0 }
        hpX = 0; hpY = 0
    }

    @inline(__always) mutating func process(_ x: Float) -> (Float, Float) {
        let d = pre[prePos]
        pre[prePos] = x
        prePos += 1
        if prePos == preLen { prePos = 0 }
        hpY = hpA * (hpY + d - hpX)
        hpX = d
        let input = hpY * 0.03   // Freeverb's fixed gain, ×2 because a mono voice feeds both channel sums
        var l: Float = 0, r: Float = 0
        for k in 0..<16 {
            let p = off[k] + pos[k]
            let out = buf[p]
            store[k] = out * damp2 + store[k] * damp1
            buf[p] = input + store[k] * feedback
            pos[k] += 1
            if pos[k] == len[k] { pos[k] = 0 }
            if k < 8 { l += out } else { r += out }
        }
        for k in 16..<24 {
            let p = off[k] + pos[k]
            let b = buf[p]
            let v = k < 20 ? l : r
            buf[p] = v + b * 0.5
            pos[k] += 1
            if pos[k] == len[k] { pos[k] = 0 }
            if k < 20 { l = b - v } else { r = b - v }
        }
        return (l, r)
    }
}

// ---- the state the IO callbacks share (plain memory; the callbacks get a raw pointer to it) ----

struct Engine {
    var ring: UnsafeMutablePointer<Float>
    var a: UnsafeMutablePointer<Atomic<Int>>
    var c: UnsafeMutablePointer<Atomic<UInt32>>
    var inUnit: AudioUnit? = nil
    var outUnit: AudioUnit? = nil
    var inABL: UnsafeMutablePointer<AudioBufferList>
    var inBuf: UnsafeMutablePointer<Float>
    var mono: UnsafeMutablePointer<Float>
    var inRate: Double, outRate: Double, step: Double
    var inFrames: Int, outFrames: Int
    // resampler and drift control (output thread only)
    var ri = 0, frac = 0.0, slip = 0.0
    var primed = false, fade = 0, last: Float = 0
    var margin = 12, marginMax = 128
    var lo = 0, hi = 0, target = 0, prime = 0, resyncAt = 0
    var winLen = 32, winN = 0, winMin = Double.infinity
    // processing (output thread only)
    var gain: Float, echo: Float, smooth: Float
    var lim: Float = 1, limRel: Float
    var rev: Reverb

    init(inRate: Double, outRate: Double, inFrames: Int, outFrames: Int, level: Float, echo: Float) {
        ring = .allocate(capacity: RING)
        ring.initialize(repeating: 0, count: RING)
        a = .allocate(capacity: A_COUNT)
        for i in 0..<A_COUNT { (a + i).initialize(to: Atomic<Int>(0)) }
        c = .allocate(capacity: C_COUNT)
        (c + C_LEVEL).initialize(to: Atomic<UInt32>(level.bitPattern))
        (c + C_ECHO).initialize(to: Atomic<UInt32>(echo.bitPattern))
        (c + C_MUTE).initialize(to: Atomic<UInt32>(0))
        inBuf = .allocate(capacity: MAX_FRAMES)
        inBuf.initialize(repeating: 0, count: MAX_FRAMES)
        mono = .allocate(capacity: MAX_FRAMES)
        mono.initialize(repeating: 0, count: MAX_FRAMES)
        inABL = .allocate(capacity: 1)
        inABL.initialize(to: AudioBufferList(mNumberBuffers: 1, mBuffers: AudioBuffer(
            mNumberChannels: 1, mDataByteSize: UInt32(MAX_FRAMES * 4), mData: UnsafeMutableRawPointer(inBuf))))
        self.inRate = inRate
        self.outRate = outRate
        step = inRate / outRate
        self.inFrames = inFrames
        self.outFrames = outFrames
        gain = level
        self.echo = echo
        smooth = Float(1 - exp(-1 / (0.02 * outRate)))     // 20 ms glide for level/echo changes
        limRel = Float(1 - exp(-1 / (0.08 * outRate)))     // 80 ms limiter release
        rev = Reverb(rate: outRate)
        winLen = max(8, Int(0.02 * outRate / Double(max(outFrames, 1))))
        setBand()
    }

    // The fill band (input samples left after a read), judged on its minimum over ~20 ms. The writer adds a
    // whole buffer at a time. At equal rates the two callbacks keep their order for seconds, then swap as the
    // clocks drift, and that read sees no new input: the low edge must hold a spare buffer for it. At different
    // rates the order swaps every few buffers, so the minimum already includes it. Plus a margin for jitter,
    // which grows a little after each underrun.
    mutating func setBand() {
        let use = Int((Double(outFrames) * step).rounded(.up))
        let b = max(inFrames, use)
        let sameRate = abs(step - 1) < 1e-9
        lo = (sameRate ? b : 0) + margin
        hi = lo + max(8, b / 4)
        target = (lo + hi) / 2
        prime = target + use + 1 + (sameRate ? 0 : use)   // + the next read, which may come before any new input
        resyncAt = hi + 2 * b + 64
    }

    func free() {
        a.deinitialize(count: A_COUNT)
        c.deinitialize(count: C_COUNT)
        ring.deallocate(); a.deallocate(); c.deallocate(); inBuf.deallocate(); mono.deallocate(); inABL.deallocate()
        rev.free()
    }
}

/// The expected fill (input samples) for a pair of buffer sizes, for latency estimates before starting.
func expectedRing(inFrames: Int, outFrames: Int, inRate: Double, outRate: Double) -> Double {
    let use = Int((Double(outFrames) * inRate / outRate).rounded(.up))
    let b = max(inFrames, use)
    let lo = (inRate == outRate ? b : 0) + 12, hi = lo + max(8, b / 4)
    return Double((lo + hi) / 2) + Double(inFrames) / 2   // + half a buffer: where in its cycle a write lands
}

// ---- the real-time path (also driven offline by --selftest) ----

@inline(__always)
func ringWrite(_ e: UnsafeMutablePointer<Engine>, _ src: UnsafePointer<Float>, _ n: Int) {
    let a = e.pointee.a
    let w = a[A_W].load(ordering: .relaxed)
    let r = a[A_R].load(ordering: .acquiring)
    var count = n
    let free = RING - (w - r)
    if count > free {
        _ = a[A_OVER].wrappingAdd(1, ordering: .relaxed)
        count = max(0, free)
    }
    let ring = e.pointee.ring, mask = RING - 1
    for i in 0..<count { ring[(w + i) & mask] = src[i] }
    a[A_W].store(w + count, ordering: .releasing)
}

/// `n` output samples from the ring: linear-interpolation resampling plus drift control on the fill.
@inline(__always)
func ringRead(_ e: UnsafeMutablePointer<Engine>, _ dst: UnsafeMutablePointer<Float>, _ n: Int) {
    if n <= 0 { return }
    let a = e.pointee.a
    var w = a[A_W].load(ordering: .acquiring)
    let ring = e.pointee.ring, mask = RING - 1
    var ri = e.pointee.ri, frac = e.pointee.frac
    if !e.pointee.primed {
        if w - ri < e.pointee.prime {   // still filling: silence
            for i in 0..<n { dst[i] = 0 }
            return
        }
        ri = w - e.pointee.prime         // start at exactly the target fill (anything older is stale)
        frac = 0
        e.pointee.primed = true
        e.pointee.fade = 0
        e.pointee.slip = 0
        e.pointee.winN = 0
        e.pointee.winMin = .infinity
    }
    let step = e.pointee.step
    var slip = e.pointee.slip, fade = e.pointee.fade
    var i = 0
    while i < n {
        if ri + 1 >= w {
            w = a[A_W].load(ordering: .acquiring)
            if ri + 1 >= w { break }
        }
        let x0 = ring[ri & mask], x1 = ring[(ri + 1) & mask]
        var y = x0 + Float(frac) * (x1 - x0)
        if fade < FADE {
            y *= Float(fade) / Float(FADE)
            fade += 1
        }
        dst[i] = y
        var adv = step
        if slip != 0 {
            let d = max(-SLEW, min(SLEW, slip))
            slip -= d
            adv += d
        }
        frac += adv
        let k = Int(frac)
        ri += k
        frac -= Double(k)
        i += 1
    }
    if i < n {
        // Underrun: let the last sample die away instead of clicking, refill, and widen the margin a little.
        var last = i > 0 ? dst[i - 1] : e.pointee.last
        while i < n {
            last *= 0.9
            dst[i] = last
            i += 1
        }
        _ = a[A_UNDER].wrappingAdd(1, ordering: .relaxed)
        e.pointee.primed = false
        e.pointee.margin = min(e.pointee.margin + 8, e.pointee.marginMax)
        e.pointee.setBand()
    } else {
        let fill = Double(w - ri) - frac
        _ = a[A_FILLSUM].wrappingAdd(Int(fill * 16), ordering: .relaxed)
        _ = a[A_FILLN].wrappingAdd(1, ordering: .relaxed)
        var winMin = min(e.pointee.winMin, fill)
        e.pointee.winN += 1
        if e.pointee.winN >= e.pointee.winLen {
            if winMin > Double(e.pointee.resyncAt) {        // after a stall: jump back instead of crawling
                ri += Int(winMin) - e.pointee.target
                _ = a[A_RESYNC].wrappingAdd(1, ordering: .relaxed)
            } else if slip == 0 && winMin > Double(e.pointee.hi) {
                slip = 1
                _ = a[A_DROP].wrappingAdd(1, ordering: .relaxed)
            } else if slip == 0 && winMin < Double(e.pointee.lo) {
                slip = -1
                _ = a[A_DUP].wrappingAdd(1, ordering: .relaxed)
            }
            e.pointee.winN = 0
            winMin = .infinity
        }
        e.pointee.winMin = winMin
    }
    e.pointee.ri = ri
    e.pointee.frac = frac
    e.pointee.slip = slip
    e.pointee.fade = fade
    e.pointee.last = dst[n - 1]
    a[A_R].store(ri, ordering: .releasing)
}

@inline(__always)
func meter(_ e: UnsafeMutablePointer<Engine>, _ x: UnsafePointer<Float>, _ n: Int) {
    var p: Float = 0
    for i in 0..<n { p = max(p, abs(x[i])) }
    let v = Int(min(p, 4) * 1_000_000)
    let a = e.pointee.a
    if v > a[A_PEAK].load(ordering: .relaxed) { a[A_PEAK].store(v, ordering: .relaxed) }
}

/// Level, reverb and limiter: mono voice in, stereo (or mono) out.
@inline(__always)
func processBlock(_ e: UnsafeMutablePointer<Engine>, _ src: UnsafePointer<Float>, _ L: UnsafeMutablePointer<Float>,
                  _ R: UnsafeMutablePointer<Float>?, _ n: Int) {
    let c = e.pointee.c
    let level = Float(bitPattern: c[C_LEVEL].load(ordering: .relaxed))
    let echo = Float(bitPattern: c[C_ECHO].load(ordering: .relaxed))
    let muted = c[C_MUTE].load(ordering: .relaxed) != 0
    var g = e.pointee.gain, w = e.pointee.echo, lim = e.pointee.lim
    let k = e.pointee.smooth, rel = e.pointee.limRel
    var limited = 0
    for i in 0..<n {
        g += (level - g) * k
        w += (echo - w) * k
        let x = src[i] * g
        let (rl, rr) = e.pointee.rev.process(x)
        var l = x + w * rl, r = x + w * rr
        let peak = max(abs(l), abs(r))
        lim += (1 - lim) * rel
        if !peak.isFinite {             // never pass garbage on (and clear whatever produced it)
            e.pointee.rev.reset()
            l = 0; r = 0; lim = 1
        } else if peak * lim > LIMIT {  // instant attack: the output can never exceed LIMIT
            lim = LIMIT / peak
            limited += 1
        }
        l *= lim
        r *= lim
        if muted { l = 0; r = 0 }
        if let R {
            L[i] = l
            R[i] = r
        } else {
            L[i] = 0.5 * (l + r)
        }
    }
    e.pointee.gain = g
    e.pointee.echo = w
    e.pointee.lim = lim
    if limited > 0 { _ = e.pointee.a[A_LIMIT].wrappingAdd(limited, ordering: .relaxed) }
}

@inline(__always)
func silence(_ abl: UnsafeMutablePointer<AudioBufferList>) {
    for b in UnsafeMutableAudioBufferListPointer(abl) where b.mData != nil {
        memset(b.mData, 0, Int(b.mDataByteSize))
    }
}

// Input AUHAL (two-device mode): pull the mic samples and push them into the ring.
let inputProc: AURenderCallback = { ctx, flags, ts, _, frames, _ in
    let e = ctx.assumingMemoryBound(to: Engine.self)
    let n = Int(frames)
    guard n <= MAX_FRAMES, let unit = e.pointee.inUnit else { return noErr }
    let abl = e.pointee.inABL
    abl.pointee.mBuffers.mDataByteSize = UInt32(n * 4)
    abl.pointee.mBuffers.mData = UnsafeMutableRawPointer(e.pointee.inBuf)
    if AudioUnitRender(unit, flags, ts, 1, frames, abl) != noErr {
        _ = e.pointee.a[A_INERR].wrappingAdd(1, ordering: .relaxed)
        return noErr
    }
    meter(e, e.pointee.inBuf, n)
    ringWrite(e, e.pointee.inBuf, n)
    return noErr
}

// Output AUHAL (two-device mode): ring → level/reverb/limiter → headphones.
let outputProc: AURenderCallback = { ctx, _, _, _, frames, abl in
    let e = ctx.assumingMemoryBound(to: Engine.self)
    let n = Int(frames)
    guard let abl else { return noErr }
    let out = UnsafeMutableAudioBufferListPointer(abl)
    guard n > 0, n <= MAX_FRAMES, out.count > 0, let l = out[0].mData?.assumingMemoryBound(to: Float.self) else {
        silence(abl)
        return noErr
    }
    let r = out.count > 1 ? out[1].mData?.assumingMemoryBound(to: Float.self) : nil
    ringRead(e, e.pointee.mono, n)
    processBlock(e, e.pointee.mono, l, r, n)
    return noErr
}

// One device for both: pull this cycle's input inside the output callback (no ring, no drift).
let duplexProc: AURenderCallback = { ctx, flags, ts, _, frames, abl in
    let e = ctx.assumingMemoryBound(to: Engine.self)
    let n = Int(frames)
    guard let abl else { return noErr }
    let out = UnsafeMutableAudioBufferListPointer(abl)
    guard n > 0, n <= MAX_FRAMES, out.count > 0, let unit = e.pointee.outUnit,
          let l = out[0].mData?.assumingMemoryBound(to: Float.self) else {
        silence(abl)
        return noErr
    }
    let r = out.count > 1 ? out[1].mData?.assumingMemoryBound(to: Float.self) : nil
    let inABL = e.pointee.inABL
    inABL.pointee.mBuffers.mDataByteSize = UInt32(n * 4)
    inABL.pointee.mBuffers.mData = UnsafeMutableRawPointer(e.pointee.inBuf)
    if AudioUnitRender(unit, flags, ts, 1, frames, inABL) != noErr {
        _ = e.pointee.a[A_INERR].wrappingAdd(1, ordering: .relaxed)
        silence(abl)
        return noErr
    }
    let x = e.pointee.inBuf
    var fade = e.pointee.fade
    if fade < FADE {
        for i in 0..<n where fade < FADE {
            x[i] *= Float(fade) / Float(FADE)
            fade += 1
        }
        e.pointee.fade = fade
    }
    meter(e, x, n)
    processBlock(e, x, l, r, n)
    return noErr
}

// ---- device properties (no IO) ----

let SYSTEM = AudioObjectID(kAudioObjectSystemObject)
let DS_SPEAKER: UInt32 = 0x6973_706B    // 'ispk' internal speakers
let DS_HEADPHONES: UInt32 = 0x6864_706E // 'hdpn' headphones

func address(_ sel: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal)
    -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: sel, mScope: scope, mElement: kAudioObjectPropertyElementMain)
}

func getU32(_ id: AudioObjectID, _ sel: AudioObjectPropertySelector,
            _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> UInt32? {
    var a = address(sel, scope)
    guard AudioObjectHasProperty(id, &a) else { return nil }
    var v: UInt32 = 0
    var size = UInt32(MemoryLayout<UInt32>.size)
    return AudioObjectGetPropertyData(id, &a, 0, nil, &size, &v) == noErr ? v : nil
}

func getF64(_ id: AudioObjectID, _ sel: AudioObjectPropertySelector) -> Double? {
    var a = address(sel)
    guard AudioObjectHasProperty(id, &a) else { return nil }
    var v: Float64 = 0
    var size = UInt32(MemoryLayout<Float64>.size)
    return AudioObjectGetPropertyData(id, &a, 0, nil, &size, &v) == noErr ? v : nil
}

func getString(_ id: AudioObjectID, _ sel: AudioObjectPropertySelector) -> String? {
    var a = address(sel)
    guard AudioObjectHasProperty(id, &a) else { return nil }
    var v: Unmanaged<CFString>? = nil
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    let st = withUnsafeMutablePointer(to: &v) { AudioObjectGetPropertyData(id, &a, 0, nil, &size, $0) }
    guard st == noErr, let s = v?.takeRetainedValue() else { return nil }
    return s as String
}

func getIDs(_ id: AudioObjectID, _ sel: AudioObjectPropertySelector,
            _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> [AudioObjectID] {
    var a = address(sel, scope)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(id, &a, 0, nil, &size) == noErr, size > 0 else { return [] }
    var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    guard AudioObjectGetPropertyData(id, &a, 0, nil, &size, &ids) == noErr else { return [] }
    return Array(ids.prefix(Int(size) / MemoryLayout<AudioObjectID>.size))
}

func channelCount(_ id: AudioObjectID, _ scope: AudioObjectPropertyScope) -> Int {
    var a = address(kAudioDevicePropertyStreamConfiguration, scope)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(id, &a, 0, nil, &size) == noErr, size > 0 else { return 0 }
    let raw = UnsafeMutableRawPointer.allocate(byteCount: Int(size), alignment: 16)
    defer { raw.deallocate() }
    guard AudioObjectGetPropertyData(id, &a, 0, nil, &size, raw) == noErr else { return 0 }
    return UnsafeMutableAudioBufferListPointer(raw.assumingMemoryBound(to: AudioBufferList.self))
        .reduce(0) { $0 + Int($1.mNumberChannels) }
}

func bufferRange(_ id: AudioObjectID) -> (Int, Int) {
    var a = address(kAudioDevicePropertyBufferFrameSizeRange)
    var r = AudioValueRange()
    var size = UInt32(MemoryLayout<AudioValueRange>.size)
    guard AudioObjectGetPropertyData(id, &a, 0, nil, &size, &r) == noErr else { return (32, 4096) }
    return (Int(r.mMinimum), Int(r.mMaximum))
}

/// Device latency, safety offset and stream latency in frames, for one direction.
func latencyFrames(_ id: AudioObjectID, _ scope: AudioObjectPropertyScope) -> (Int, Int, Int) {
    let dev = Int(getU32(id, kAudioDevicePropertyLatency, scope) ?? 0)
    let safety = Int(getU32(id, kAudioDevicePropertySafetyOffset, scope) ?? 0)
    let stream = getIDs(id, kAudioDevicePropertyStreams, scope).first
        .flatMap { getU32($0, kAudioStreamPropertyLatency) }.map(Int.init) ?? 0
    return (dev, safety, stream)
}

func fourCC(_ v: UInt32) -> String {
    let bytes = [24, 16, 8, 0].map { UInt8((v >> UInt32($0)) & 0xff) }
    return bytes.allSatisfy({ $0 >= 32 && $0 < 127 }) ? String(decoding: bytes, as: UTF8.self) : String(v)
}

func transportName(_ t: UInt32) -> String {
    switch t {
    case kAudioDeviceTransportTypeBuiltIn: return "built-in"
    case kAudioDeviceTransportTypeUSB: return "usb"
    case kAudioDeviceTransportTypeBluetooth, kAudioDeviceTransportTypeBluetoothLE: return "bluetooth"
    case kAudioDeviceTransportTypeAggregate: return "aggregate"
    case kAudioDeviceTransportTypeVirtual: return "virtual"
    case kAudioDeviceTransportTypeHDMI: return "hdmi"
    case kAudioDeviceTransportTypeDisplayPort: return "displayport"
    case kAudioDeviceTransportTypeAirPlay: return "airplay"
    case kAudioDeviceTransportTypeThunderbolt: return "thunderbolt"
    case kAudioDeviceTransportTypePCI: return "pci"
    default: return fourCC(t)
    }
}

struct Dev {
    var id: AudioDeviceID
    var uid: String, name: String
    var inCh: Int, outCh: Int
    var transport: UInt32
    var rate: Double
    var bufMin: Int, bufMax: Int, buf: Int
    var dataSource: UInt32?
    var inLat: (Int, Int, Int), outLat: (Int, Int, Int)
    var speakerInside = false   // an aggregate (Multi-Output) device that includes the built-in speakers

    init?(_ id: AudioDeviceID, nested: Bool = false) {
        guard let uid = getString(id, kAudioDevicePropertyDeviceUID) else { return nil }
        if getU32(id, kAudioDevicePropertyIsHidden) == 1 { return nil }
        self.id = id
        self.uid = uid
        name = getString(id, kAudioObjectPropertyName) ?? uid
        inCh = channelCount(id, kAudioObjectPropertyScopeInput)
        outCh = channelCount(id, kAudioObjectPropertyScopeOutput)
        transport = getU32(id, kAudioDevicePropertyTransportType) ?? 0
        rate = getF64(id, kAudioDevicePropertyNominalSampleRate) ?? 48000
        (bufMin, bufMax) = bufferRange(id)
        buf = Int(getU32(id, kAudioDevicePropertyBufferFrameSize) ?? 512)
        dataSource = outCh > 0 ? getU32(id, kAudioDevicePropertyDataSource, kAudioObjectPropertyScopeOutput) : nil
        inLat = inCh > 0 ? latencyFrames(id, kAudioObjectPropertyScopeInput) : (0, 0, 0)
        outLat = outCh > 0 ? latencyFrames(id, kAudioObjectPropertyScopeOutput) : (0, 0, 0)
        if !nested && transport == kAudioDeviceTransportTypeAggregate {
            speakerInside = getIDs(id, kAudioAggregateDevicePropertyActiveSubDeviceList)
                .contains { Dev($0, nested: true)?.speakers == true }
        }
    }

    var builtIn: Bool { transport == kAudioDeviceTransportTypeBuiltIn }
    /// The Mac's own headphone jack (Apple silicon shows it as its own device; Intel Macs as a data source).
    var headphones: Bool {
        guard builtIn, outCh > 0 else { return false }
        if let ds = dataSource { return ds == DS_HEADPHONES }
        return (uid + " " + name).lowercased().contains("headphone")
    }
    /// Built-in output that isn't clearly headphones counts as speakers: a live mic must never play there.
    var speakers: Bool { (builtIn && outCh > 0 && !headphones) || speakerInside }

    func json(defaultIn: AudioDeviceID?, defaultOut: AudioDeviceID?) -> [String: Any] {
        var d: [String: Any] = [
            "uid": uid, "name": name, "input_channels": inCh, "output_channels": outCh,
            "transport": transportName(transport), "sample_rate": rate, "buffer_frames": buf,
            "buffer_range": [bufMin, bufMax], "default_input": id == defaultIn, "default_output": id == defaultOut,
        ]
        if inCh > 0 { d["input_latency"] = ["device": inLat.0, "safety": inLat.1, "stream": inLat.2] }
        if outCh > 0 {
            d["output_latency"] = ["device": outLat.0, "safety": outLat.1, "stream": outLat.2]
            d["data_source"] = dataSource.map(fourCC) ?? NSNull()
            d["headphones"] = headphones
            d["speakers"] = speakers
        }
        return d
    }
}

func allDevices() -> [Dev] { getIDs(SYSTEM, kAudioHardwarePropertyDevices).compactMap { Dev($0) } }

func r2(_ x: Double) -> Double { x.isFinite ? (x * 100).rounded() / 100 : 0 }

func num(_ v: Any?) -> Double? {
    guard let n = v as? NSNumber else { return nil }
    let d = n.doubleValue
    return d.isFinite ? d : nil
}

/// Round-trip estimate: each direction's device latency + safety offset + stream latency + IO buffer, plus the
/// ring between two devices.
func latencyReport(_ i: Dev, _ o: Dev, inFrames: Int, outFrames: Int, ringFill: Double?) -> [String: Any] {
    let inMs = Double(i.inLat.0 + i.inLat.1 + i.inLat.2 + inFrames) / i.rate * 1000
    let outMs = Double(o.outLat.0 + o.outLat.1 + o.outLat.2 + outFrames) / o.rate * 1000
    let ringMs = (ringFill ?? 0) / i.rate * 1000
    return [
        "total_ms": r2(inMs + outMs + ringMs), "input_ms": r2(inMs), "output_ms": r2(outMs), "ring_ms": r2(ringMs),
        "input": ["device": i.inLat.0, "safety": i.inLat.1, "stream": i.inLat.2, "buffer": inFrames, "rate": i.rate],
        "output": ["device": o.outLat.0, "safety": o.outLat.1, "stream": o.outLat.2, "buffer": outFrames, "rate": o.rate],
    ]
}

struct Failure: Error {
    let code: String
    let message: String
}

let SPEAKERS_MESSAGE = "Plug your headphones into the Mac's headphone jack first. Pitchline won't play your live mic "
    + "through the Mac's speakers: it would howl."

// ---- AUHAL setup ----

func check(_ st: OSStatus, _ what: String) throws {
    if st != noErr {
        throw Failure(code: "coreaudio", message: "Couldn't start live monitoring (CoreAudio error \(fourCC(UInt32(bitPattern: st))) while \(what)).")
    }
}

func setProp<T>(_ unit: AudioUnit, _ prop: AudioUnitPropertyID, _ scope: AudioUnitScope, _ element: UInt32,
                _ value: T, _ what: String) throws {
    try check(withUnsafePointer(to: value) { AudioUnitSetProperty(unit, prop, scope, element, $0, UInt32(MemoryLayout<T>.size)) },
              what)
}

func floatFormat(rate: Double, channels: Int) -> AudioStreamBasicDescription {
    AudioStreamBasicDescription(mSampleRate: rate, mFormatID: kAudioFormatLinearPCM,
                                mFormatFlags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked | kAudioFormatFlagIsNonInterleaved,
                                mBytesPerPacket: 4, mFramesPerPacket: 1, mBytesPerFrame: 4,
                                mChannelsPerFrame: UInt32(channels), mBitsPerChannel: 32, mReserved: 0)
}

func hardwareRate(_ unit: AudioUnit, _ scope: AudioUnitScope, _ element: UInt32) -> Double? {
    var f = AudioStreamBasicDescription()
    var size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
    guard AudioUnitGetProperty(unit, kAudioUnitProperty_StreamFormat, scope, element, &f, &size) == noErr,
          f.mSampleRate > 0 else { return nil }
    return f.mSampleRate
}

func makeUnit(device: Dev, input: Bool, output: Bool, frames: Int) throws -> AudioUnit {
    var desc = AudioComponentDescription(componentType: kAudioUnitType_Output, componentSubType: kAudioUnitSubType_HALOutput,
                                         componentManufacturer: kAudioUnitManufacturer_Apple, componentFlags: 0,
                                         componentFlagsMask: 0)
    guard let comp = AudioComponentFindNext(nil, &desc) else {
        throw Failure(code: "coreaudio", message: "Couldn't start live monitoring (no HAL output unit).")
    }
    var unit: AudioUnit?
    try check(AudioComponentInstanceNew(comp, &unit), "creating the audio unit")
    guard let u = unit else { throw Failure(code: "coreaudio", message: "Couldn't start live monitoring.") }
    do {
        try setProp(u, kAudioOutputUnitProperty_EnableIO, kAudioUnitScope_Input, 1, UInt32(input ? 1 : 0), "enabling input")
        try setProp(u, kAudioOutputUnitProperty_EnableIO, kAudioUnitScope_Output, 0, UInt32(output ? 1 : 0), "enabling output")
        try setProp(u, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0, device.id, "choosing \(device.name)")
        // The IO buffer size is per process: this doesn't change it for Pitchline's other audio.
        var f = UInt32(frames)
        if AudioUnitSetProperty(u, kAudioDevicePropertyBufferFrameSize, kAudioUnitScope_Global, 0, &f, 4) != noErr {
            var a = address(kAudioDevicePropertyBufferFrameSize)
            _ = AudioObjectSetPropertyData(device.id, &a, 0, nil, 4, &f)
        }
    } catch {
        AudioComponentInstanceDispose(u)
        throw error
    }
    return u
}

/// Test aid: set up the output unit exactly as `start` does and initialise it, without starting it (no sound,
/// no mic), so the CoreAudio setup can be checked on a real device.
func probeOutput(uid: String, frames: Int) -> [String: Any] {
    guard let o = allDevices().first(where: { $0.uid == uid && $0.outCh > 0 }) else { return ["ok": false, "error": "no such output"] }
    let fo = max(o.bufMin, min(o.bufMax, frames))
    do {
        let u = try makeUnit(device: o, input: false, output: true, frames: fo)
        defer { AudioUnitUninitialize(u); AudioComponentInstanceDispose(u) }
        let rate = hardwareRate(u, kAudioUnitScope_Output, 0) ?? o.rate
        try setProp(u, kAudioUnitProperty_StreamFormat, kAudioUnitScope_Input, 0,
                    floatFormat(rate: rate, channels: min(2, max(1, o.outCh))), "setting the headphone format")
        let e = UnsafeMutablePointer<Engine>.allocate(capacity: 1)
        e.initialize(to: Engine(inRate: rate, outRate: rate, inFrames: fo, outFrames: fo, level: 0, echo: 0))
        defer { e.pointee.free(); e.deinitialize(count: 1); e.deallocate() }
        try setProp(u, kAudioUnitProperty_SetRenderCallback, kAudioUnitScope_Input, 0,
                    AURenderCallbackStruct(inputProc: outputProc, inputProcRefCon: UnsafeMutableRawPointer(e)),
                    "connecting the headphones")
        try check(AudioUnitInitialize(u), "preparing audio")
        let actual = Int(getU32(o.id, kAudioDevicePropertyBufferFrameSize) ?? 0)
        return ["ok": true, "name": o.name, "rate": rate, "requested_frames": fo, "frames": actual]
    } catch let f as Failure {
        return ["ok": false, "error": f.message]
    } catch {
        return ["ok": false, "error": "\(error)"]
    }
}

// ---- control (one serial queue: stdin commands and device notifications) ----

final class Controller {
    let queue: DispatchQueue
    var eng: UnsafeMutablePointer<Engine>?
    var units: [AudioUnit] = []
    var inDev: Dev?, outDev: Dev?
    var duplex = false
    var inFrames = 0, outFrames = 0
    var level: Float = 0.8, echo: Float = 0.25
    var requested = 32
    var startedAt = Date()
    var lastStart: [String: Any] = [:]
    var avgFill: Double = 0
    var overloads = 0
    var listeners: [(AudioObjectID, AudioObjectPropertyAddress, AudioObjectPropertyListenerBlock)] = []

    init(queue: DispatchQueue) { self.queue = queue }

    func emit(_ obj: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: obj), let s = String(data: data, encoding: .utf8)
        else { return }
        print(s)
        fflush(stdout)
    }

    func receive(_ line: String) {
        guard let data = line.data(using: .utf8),
              let msg = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            emit(["ok": false, "error": "bad request"])
            return
        }
        var reply = handle(msg)
        if let id = msg["id"] { reply["id"] = id }
        emit(reply)
    }

    func handle(_ m: [String: Any]) -> [String: Any] {
        switch m["cmd"] as? String ?? "" {
        case "list": return list()
        case "start": return start(m)
        case "set": return set(m)
        case "stop":
            stop(nil)
            return ["ok": true, "running": false]
        case "status": return status()
        case "estimate": return estimate(m)
        default: return ["ok": false, "error": "unknown command"]
        }
    }

    func list() -> [String: Any] {
        let di = getU32(SYSTEM, kAudioHardwarePropertyDefaultInputDevice)
        let dout = getU32(SYSTEM, kAudioHardwarePropertyDefaultOutputDevice)
        return ["ok": true, "devices": allDevices().map { $0.json(defaultIn: di, defaultOut: dout) }]
    }

    func applyParams(_ m: [String: Any]) {
        if let v = num(m["level"]) { level = Float(max(0, min(2, v))) }
        if let v = num(m["echo"]) { echo = Float(max(0, min(1, v))) }
    }

    /// Mic: the given UID or the system default input. Output: the given UID or the Mac's headphone jack.
    func resolve(_ m: [String: Any]) throws -> (Dev, Dev) {
        let devs = allDevices()
        let inUID = m["input"] as? String ?? "", outUID = m["output"] as? String ?? ""
        let input: Dev
        if inUID.isEmpty {
            let def = getU32(SYSTEM, kAudioHardwarePropertyDefaultInputDevice)
            guard let d = devs.first(where: { $0.id == def && $0.inCh > 0 }) else {
                throw Failure(code: "no_input", message: "No microphone found. Plug in your mic.")
            }
            input = d
        } else {
            guard let d = devs.first(where: { $0.uid == inUID && $0.inCh > 0 }) else {
                throw Failure(code: "input_missing", message: "That microphone isn't connected.")
            }
            input = d
        }
        let output: Dev
        if outUID.isEmpty {
            guard let d = devs.first(where: { $0.headphones }) else {
                throw Failure(code: "speakers", message: SPEAKERS_MESSAGE)
            }
            output = d
        } else {
            guard let d = devs.first(where: { $0.uid == outUID && $0.outCh > 0 }) else {
                throw Failure(code: "output_missing", message: "That headphone output isn't connected.")
            }
            if d.speakers { throw Failure(code: "speakers", message: SPEAKERS_MESSAGE) }
            output = d
        }
        return (input, output)
    }

    func devInfo(_ d: Dev, frames: Int) -> [String: Any] {
        ["uid": d.uid, "name": d.name, "transport": transportName(d.transport), "sample_rate": d.rate, "frames": frames]
    }

    func warnings(_ i: Dev, _ o: Dev) -> [String] {
        var w: [String] = []
        if o.transport == kAudioDeviceTransportTypeBluetooth || o.transport == kAudioDeviceTransportTypeBluetoothLE {
            w.append("Bluetooth headphones add a lot of delay. Use a cable to the Mac's headphone jack.")
        }
        if [kAudioDeviceTransportTypeHDMI, kAudioDeviceTransportTypeDisplayPort, kAudioDeviceTransportTypeAirPlay]
            .contains(o.transport) {
            w.append("If \(o.name) plays through speakers, the mic will feed back. Use headphones.")
        }
        if i.rate != o.rate { w.append("The mic and headphones run at different sample rates, so Pitchline converts between them.") }
        return w
    }

    /// What starting would give, from device properties alone (no audio is opened).
    func estimate(_ m: [String: Any]) -> [String: Any] {
        let want = Int(num(m["frames"]) ?? Double(requested))
        do {
            let (i, o) = try resolve(m)
            let fi = max(i.bufMin, min(i.bufMax, want)), fo = max(o.bufMin, min(o.bufMax, want))
            let same = i.id == o.id
            let ring = same ? nil : expectedRing(inFrames: fi, outFrames: fo, inRate: i.rate, outRate: o.rate)
            var r: [String: Any] = ["ok": true, "duplex": same, "input": devInfo(i, frames: fi), "output": devInfo(o, frames: fo)]
            r["latency"] = latencyReport(i, o, inFrames: fi, outFrames: fo, ringFill: ring)
            r["latency_ms"] = (r["latency"] as? [String: Any])?["total_ms"]
            r["warnings"] = warnings(i, o)
            return r
        } catch let f as Failure {
            return ["ok": false, "error": f.message, "code": f.code]
        } catch {
            return ["ok": false, "error": "\(error)", "code": "error"]
        }
    }

    func start(_ m: [String: Any]) -> [String: Any] {
        stop(nil)
        applyParams(m)
        if let f = num(m["frames"]) { requested = max(8, min(1024, Int(f))) }
        let channel = Int(num(m["channel"]) ?? 0)
        do {
            let (i, o) = try resolve(m)
            try open(i, o, channel: max(0, min(i.inCh - 1, channel)))
            lastStart = m
            var s = status()
            s["warnings"] = warnings(i, o)
            return s
        } catch let f as Failure {
            teardown()
            return ["ok": false, "running": false, "error": f.message, "code": f.code]
        } catch {
            teardown()
            return ["ok": false, "running": false, "error": "\(error)", "code": "error"]
        }
    }

    func open(_ i: Dev, _ o: Dev, channel: Int) throws {
        duplex = i.id == o.id
        let fi = max(i.bufMin, min(i.bufMax, requested)), fo = max(o.bufMin, min(o.bufMax, requested))
        let inUnit = try makeUnit(device: i, input: true, output: duplex, frames: fi)
        units.append(inUnit)
        let outUnit = duplex ? inUnit : try makeUnit(device: o, input: false, output: true, frames: fo)
        if !duplex { units.append(outUnit) }
        // Client formats at the devices' own rates (AUHAL can't resample input; we resample between devices).
        let inRate = hardwareRate(inUnit, kAudioUnitScope_Input, 1) ?? i.rate
        let outRate = hardwareRate(outUnit, kAudioUnitScope_Output, 0) ?? o.rate
        guard inRate > 0, outRate > 0 else {
            throw Failure(code: "coreaudio", message: "Couldn't start live monitoring (a device reports no sample rate).")
        }
        try setProp(inUnit, kAudioUnitProperty_StreamFormat, kAudioUnitScope_Output, 1, floatFormat(rate: inRate, channels: 1),
                    "setting the mic format")
        var map: [Int32] = [Int32(channel)]
        _ = AudioUnitSetProperty(inUnit, kAudioOutputUnitProperty_ChannelMap, kAudioUnitScope_Output, 1, &map, 4)
        let outCh = min(2, max(1, o.outCh))
        try setProp(outUnit, kAudioUnitProperty_StreamFormat, kAudioUnitScope_Input, 0, floatFormat(rate: outRate, channels: outCh),
                    "setting the headphone format")
        for u in units {
            var maxFrames = UInt32(MAX_FRAMES)
            _ = AudioUnitSetProperty(u, kAudioUnitProperty_MaximumFramesPerSlice, kAudioUnitScope_Global, 0, &maxFrames, 4)
        }
        let e = UnsafeMutablePointer<Engine>.allocate(capacity: 1)
        e.initialize(to: Engine(inRate: inRate, outRate: outRate, inFrames: fi, outFrames: fo, level: level, echo: echo))
        e.pointee.inUnit = inUnit
        e.pointee.outUnit = outUnit
        eng = e
        let ctx = UnsafeMutableRawPointer(e)
        if duplex {
            try setProp(outUnit, kAudioUnitProperty_SetRenderCallback, kAudioUnitScope_Input, 0,
                        AURenderCallbackStruct(inputProc: duplexProc, inputProcRefCon: ctx), "connecting audio")
        } else {
            try setProp(inUnit, kAudioOutputUnitProperty_SetInputCallback, kAudioUnitScope_Global, 0,
                        AURenderCallbackStruct(inputProc: inputProc, inputProcRefCon: ctx), "connecting the mic")
            try setProp(outUnit, kAudioUnitProperty_SetRenderCallback, kAudioUnitScope_Input, 0,
                        AURenderCallbackStruct(inputProc: outputProc, inputProcRefCon: ctx), "connecting the headphones")
        }
        for u in units { try check(AudioUnitInitialize(u), "preparing audio") }
        // The sizes the devices actually took; set before any callback runs.
        inFrames = Int(getU32(i.id, kAudioDevicePropertyBufferFrameSize) ?? UInt32(fi))
        outFrames = Int(getU32(o.id, kAudioDevicePropertyBufferFrameSize) ?? UInt32(fo))
        e.pointee.inFrames = inFrames
        e.pointee.outFrames = outFrames
        e.pointee.winLen = max(8, Int(0.02 * outRate / Double(max(outFrames, 1))))
        e.pointee.setBand()
        inDev = i
        outDev = o
        avgFill = duplex ? 0 : expectedRing(inFrames: inFrames, outFrames: outFrames, inRate: inRate, outRate: outRate)
            - Double(inFrames) / 2
        overloads = 0
        for u in units { try check(AudioOutputUnitStart(u), "starting audio") }   // input first: it fills the ring
        startedAt = Date()
        watch(i, o)
    }

    func set(_ m: [String: Any]) -> [String: Any] {
        applyParams(m)
        if let e = eng {
            e.pointee.c[C_LEVEL].store(level.bitPattern, ordering: .relaxed)
            e.pointee.c[C_ECHO].store(echo.bitPattern, ordering: .relaxed)
        }
        return ["ok": true, "running": eng != nil, "level": Double(level), "echo": Double(echo)]
    }

    func teardown() {
        for u in units.reversed() { AudioOutputUnitStop(u) }
        for u in units {
            AudioUnitUninitialize(u)
            AudioComponentInstanceDispose(u)
        }
        units = []
        if let e = eng {   // the units are gone, so no IO callback can still be using it
            e.pointee.free()
            e.deinitialize(count: 1)
            e.deallocate()
            eng = nil
        }
        inDev = nil
        outDev = nil
    }

    func stop(_ reason: Failure?) {
        for (id, a, block) in listeners {
            var addr = a
            AudioObjectRemovePropertyListenerBlock(id, &addr, queue, block)
        }
        listeners = []
        let wasRunning = eng != nil
        teardown()
        if let reason, wasRunning { emit(["event": "stopped", "code": reason.code, "error": reason.message]) }
    }

    func listen(_ id: AudioObjectID, _ sel: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope,
                _ handler: @escaping () -> Void) {
        var a = address(sel, scope)
        let block: AudioObjectPropertyListenerBlock = { _, _ in handler() }
        if AudioObjectAddPropertyListenerBlock(id, &a, queue, block) == noErr { listeners.append((id, a, block)) }
    }

    /// Stop rather than ever play into speakers; follow device loss and sample-rate changes.
    func watch(_ i: Dev, _ o: Dev) {
        let lost = Failure(code: "device_lost", message: "The mic or headphones were disconnected, so live monitoring stopped.")
        listen(o.id, kAudioDevicePropertyDataSource, kAudioObjectPropertyScopeOutput) { [weak self] in
            guard let self, self.eng != nil, let now = Dev(o.id), now.speakers else { return }
            self.eng?.pointee.c[C_MUTE].store(1, ordering: .relaxed)
            self.stop(Failure(code: "speakers", message: "The headphones were unplugged, so live monitoring stopped."))
        }
        for d in Set([i.id, o.id]) {
            listen(d, kAudioDevicePropertyDeviceIsAlive, kAudioObjectPropertyScopeGlobal) { [weak self] in
                guard let self, self.eng != nil, getU32(d, kAudioDevicePropertyDeviceIsAlive) == 0 else { return }
                self.stop(lost)
            }
            listen(d, kAudioDevicePropertyNominalSampleRate, kAudioObjectPropertyScopeGlobal) { [weak self] in
                guard let self, self.eng != nil else { return }
                let m = self.lastStart
                self.stop(nil)
                let r = self.start(m)
                if r["ok"] as? Bool == true {
                    self.emit(["event": "restarted", "reason": "sample rate changed"])
                } else {
                    self.emit(["event": "stopped", "code": r["code"] ?? "error", "error": r["error"] ?? "stopped"])
                }
            }
            listen(d, kAudioDeviceProcessorOverload, kAudioObjectPropertyScopeGlobal) { [weak self] in
                self?.overloads += 1
            }
        }
        listen(SYSTEM, kAudioHardwarePropertyDevices, kAudioObjectPropertyScopeGlobal) { [weak self] in
            guard let self, self.eng != nil else { return }
            let ids = Set(getIDs(SYSTEM, kAudioHardwarePropertyDevices))
            if !ids.contains(i.id) || !ids.contains(o.id) { self.stop(lost) }
        }
    }

    func status() -> [String: Any] {
        var s: [String: Any] = ["ok": true, "running": eng != nil, "level": Double(level), "echo": Double(echo),
                                "requested_frames": requested]
        guard let e = eng, let i = inDev, let o = outDev else { return s }
        let a = e.pointee.a
        let n = a[A_FILLN].exchange(0, ordering: .relaxed), sum = a[A_FILLSUM].exchange(0, ordering: .relaxed)
        if n > 0 { avgFill = Double(sum) / 16 / Double(n) }
        let ring = duplex ? nil : avgFill + Double(inFrames) / 2
        let lat = latencyReport(i, o, inFrames: inFrames, outFrames: outFrames, ringFill: ring)
        let peak = Double(a[A_PEAK].exchange(0, ordering: .relaxed)) / 1e6
        s["duplex"] = duplex
        s["input"] = devInfo(i, frames: inFrames)
        s["output"] = devInfo(o, frames: outFrames)
        s["frames"] = max(inFrames, outFrames)
        s["latency"] = lat
        s["latency_ms"] = lat["total_ms"]
        s["underruns"] = a[A_UNDER].load(ordering: .relaxed)
        s["overruns"] = a[A_OVER].load(ordering: .relaxed)
        s["overloads"] = overloads
        s["input_errors"] = a[A_INERR].load(ordering: .relaxed)
        s["drift"] = ["dropped": a[A_DROP].load(ordering: .relaxed), "repeated": a[A_DUP].load(ordering: .relaxed),
                      "resyncs": a[A_RESYNC].load(ordering: .relaxed)]
        s["limited_samples"] = a[A_LIMIT].load(ordering: .relaxed)
        s["input_peak_db"] = peak > 0 ? r2(20 * log10(peak)) : -120.0
        s["uptime_s"] = r2(Date().timeIntervalSince(startedAt))
        return s
    }
}

// ---- self-test: the real-time functions driven offline on synthetic signals (no devices) ----

struct SplitMix {
    var s: UInt64
    mutating func next() -> Double {
        s &+= 0x9E37_79B9_7F4A_7C15
        var z = s
        z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
        z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
        return Double((z ^ (z >> 31)) >> 11) / Double(1 << 53)
    }
}

/// Two simulated IO threads: input buffers on a clock off by `ppm`, output buffers on the nominal clock, both
/// with up to 60 µs of scheduling lateness. `onOut` gets each output block with its presentation time.
func simulate(inRate: Double, outRate: Double, ppm: Double, frames: Int, seconds: Double, level: Float = 1, echo: Float = 0,
              signal: (Int) -> Float, onOut: (Double, UnsafePointer<Float>, Int) -> Void) -> [String: Int] {
    let e = UnsafeMutablePointer<Engine>.allocate(capacity: 1)
    e.initialize(to: Engine(inRate: inRate, outRate: outRate, inFrames: frames, outFrames: frames, level: level, echo: echo))
    defer { e.pointee.free(); e.deinitialize(count: 1); e.deallocate() }
    let src = UnsafeMutablePointer<Float>.allocate(capacity: frames), L = UnsafeMutablePointer<Float>.allocate(capacity: frames),
        R = UnsafeMutablePointer<Float>.allocate(capacity: frames)
    defer { src.deallocate(); L.deallocate(); R.deallocate() }
    var rng = SplitMix(s: UInt64(abs(ppm) * 1000 + inRate))
    let inPeriod = Double(frames) / (inRate * (1 + ppm * 1e-6)), outPeriod = Double(frames) / outRate
    let phase = 0.37 * outPeriod
    var k = 0, j = 0, idx = 0
    var nextIn = inPeriod + rng.next() * 60e-6, nextOut = phase + rng.next() * 60e-6
    while true {
        if nextIn <= nextOut {
            for i in 0..<frames { src[i] = signal(idx + i) }
            idx += frames
            ringWrite(e, src, frames)
            k += 1
            nextIn = Double(k + 1) * inPeriod + rng.next() * 60e-6
        } else {
            if nextOut > seconds { break }
            ringRead(e, e.pointee.mono, frames)
            processBlock(e, e.pointee.mono, L, R, frames)
            onOut(phase + Double(j + 1) * outPeriod, L, frames)   // a block plays one buffer after its callback
            j += 1
            nextOut = phase + Double(j) * outPeriod + rng.next() * 60e-6
        }
    }
    let a = e.pointee.a
    return ["underruns": a[A_UNDER].load(ordering: .relaxed), "dropped": a[A_DROP].load(ordering: .relaxed),
            "repeated": a[A_DUP].load(ordering: .relaxed), "resyncs": a[A_RESYNC].load(ordering: .relaxed),
            "fill16": a[A_FILLN].load(ordering: .relaxed) > 0
                ? a[A_FILLSUM].load(ordering: .relaxed) / a[A_FILLN].load(ordering: .relaxed) : 0]
}

func selftest() -> Bool {
    var ok = true
    var report: [String: Any] = [:]
    func expect(_ cond: Bool, _ what: String) {
        if !cond {
            ok = false
            FileHandle.standardError.write(Data("FAIL \(what)\n".utf8))
        }
    }
    // PITCHLINE_SELFTEST_FRAMES: the IO buffer to simulate (the app now runs at 16; 32 and 64 are its fallbacks)
    let frames = Int(ProcessInfo.processInfo.environment["PITCHLINE_SELFTEST_FRAMES"] ?? "") ?? 16, seconds = 20.0, warm = 0.5
    var cases: [[String: Any]] = []
    for (inRate, outRate, ppm) in [(48000.0, 48000.0, 200.0), (48000.0, 48000.0, -200.0), (44100.0, 48000.0, 200.0),
                                   (48000.0, 44100.0, -200.0)] {
        let inAct = inRate * (1 + ppm * 1e-6)
        let buffers = Double(frames) / inRate * 1000 + Double(frames) / outRate * 1000
        // 1) Latency: a sawtooth whose value encodes the input sample index, decoded at the output.
        let P = 2048.0
        var prev = -1.0, lats: [Double] = [], rejects = 0
        let step = inRate / outRate
        let c1 = simulate(inRate: inRate, outRate: outRate, ppm: ppm, frames: frames, seconds: seconds,
                          signal: { Float(0.5 * Double($0 % 2048) / P) }) { t0, y, n in
            for i in 0..<n {
                let t = t0 + Double(i) / outRate
                let m = Double(y[i]) / 0.5 * P
                let guess = prev >= 0 ? prev + step : (t - buffers / 1000 - 0.001) * inAct
                let g = guess.truncatingRemainder(dividingBy: P)
                // skip the warm-up and samples interpolated across the sawtooth's wrap (not real errors)
                guard t > warm, g > 2, g < P - 3, prev >= 0 || (m > 2 && m < P - 3) else {
                    if prev >= 0 { prev = guess }
                    continue
                }
                let cand = m + P * ((guess - m) / P).rounded()
                if prev >= 0 && abs(cand - guess) > 3 { rejects += 1; prev = guess; continue }
                prev = cand
                lats.append((t - cand / inAct) * 1000 - buffers)   // capture → playback, minus the two IO buffers
            }
        }
        let mean = lats.isEmpty ? 99 : lats.reduce(0, +) / Double(lats.count)
        let worst = lats.max() ?? 99
        let estimate = (Double(c1["fill16"] ?? 0) / 16 + Double(frames) / 2) / inRate * 1000
        // 2) Discontinuities: a 440 Hz sine; the biggest step between output samples vs an ideal sine's.
        let f = 440.0, amp = 0.5
        var last: Float? = nil, jump: Float = 0
        let c2 = simulate(inRate: inRate, outRate: outRate, ppm: ppm, frames: frames, seconds: seconds,
                          signal: { Float(amp * sin(2 * Double.pi * f * Double($0) / inAct)) }) { t0, y, n in
            for i in 0..<n {
                if t0 + Double(i) / outRate > warm, let p = last { jump = max(jump, abs(y[i] - p)) }
                last = y[i]
            }
        }
        let ideal = Float(2 * amp * sin(Double.pi * f / outRate))
        let one = Double(frames) / inRate * 1000
        cases.append(["in": inRate, "out": outRate, "ppm": ppm, "ring_ms_mean": r2(mean), "ring_ms_max": r2(worst),
                      "ring_ms_estimate": r2(estimate), "dropped": c2["dropped"] ?? 0, "repeated": c2["repeated"] ?? 0,
                      "underruns": (c1["underruns"] ?? 0) + (c2["underruns"] ?? 0),
                      "resyncs": (c1["resyncs"] ?? 0) + (c2["resyncs"] ?? 0),
                      "max_step_ratio": r2(Double(jump / ideal)), "decode_rejects": rejects])
        let tag = "\(Int(inRate))→\(Int(outRate)) \(ppm)ppm"
        // 2.5 buffers, but never below 1.25 ms: at 16 frames the fixed jitter margin (12 samples) is a bigger share
        expect(!lats.isEmpty && mean <= max(2.5 * one, 1.25), "\(tag): ring+resampler latency \(r2(mean)) ms > max(2.5 buffers, 1.25 ms)")
        expect(worst <= 4.5 * one, "\(tag): worst ring latency \(r2(worst)) ms")
        expect(abs(estimate - mean) <= 0.5 * one, "\(tag): status estimate \(r2(estimate)) ms vs measured \(r2(mean)) ms")
        expect(c1["underruns"] == 0 && c2["underruns"] == 0, "\(tag): underruns")
        expect(c1["resyncs"] == 0 && c2["resyncs"] == 0, "\(tag): resyncs")
        expect((c2["dropped"] ?? 0) + (c2["repeated"] ?? 0) > 0, "\(tag): drift never corrected")
        expect(jump <= ideal * 1.1, "\(tag): output step \(jump) vs sine's \(ideal)")
        expect(rejects < 50, "\(tag): \(rejects) samples out of order")
    }
    report["drift"] = cases

    // 3) Reverb: an impulse's tail decays steadily, both channels, no blow-up.
    let rate = 48000.0
    let e = UnsafeMutablePointer<Engine>.allocate(capacity: 1)
    e.initialize(to: Engine(inRate: rate, outRate: rate, inFrames: 32, outFrames: 32, level: 1, echo: 1))
    let total = Int(rate * 3)
    let x = UnsafeMutablePointer<Float>.allocate(capacity: total), L = UnsafeMutablePointer<Float>.allocate(capacity: total),
        R = UnsafeMutablePointer<Float>.allocate(capacity: total)
    x.initialize(repeating: 0, count: total)
    x[0] = 0.5
    var off = 0
    while off < total {
        let n = min(32, total - off)
        processBlock(e, x + off, L + off, R + off, n)
        off += n
    }
    func energy(_ a: Double, _ b: Double, _ p: UnsafeMutablePointer<Float>) -> Double {
        var s = 0.0
        for i in Int(a * rate)..<Int(b * rate) { s += Double(p[i] * p[i]) }
        return s
    }
    let windows = [(0.03, 0.25), (0.5, 0.7), (1.0, 1.2), (2.0, 2.2), (2.7, 2.9)].map { energy($0.0, $0.1, L) + energy($0.0, $0.1, R) }
    var differs = false
    for i in Int(0.03 * rate)..<Int(0.5 * rate) where L[i] != R[i] { differs = true; break }
    report["reverb"] = ["window_energy": windows, "stereo": differs]
    expect(windows[0] > 1e-4, "reverb: no tail")
    expect(zip(windows, windows.dropFirst()).allSatisfy { $1 < $0 }, "reverb: tail doesn't decay steadily \(windows)")
    expect(windows[4] < windows[0] * 1e-5, "reverb: tail still loud after 2.7 s")
    expect(differs, "reverb: left and right identical")

    // 4) Limiter: a hot sine and noise at the top level and full echo never exceed LIMIT; quiet input passes untouched.
    e.pointee.c[C_LEVEL].store(Float(2).bitPattern, ordering: .relaxed)
    e.pointee.gain = 2
    var rng = SplitMix(s: 7)
    for i in 0..<total { x[i] = i < total / 2 ? Float(sin(2 * Double.pi * 200 * Double(i) / rate)) : Float(rng.next() * 2 - 1) }
    off = 0
    var peak: Float = 0
    while off < total {
        let n = min(32, total - off)
        processBlock(e, x + off, L + off, R + off, n)
        for i in off..<(off + n) { peak = max(peak, abs(L[i]), abs(R[i])) }
        off += n
    }
    expect(peak <= LIMIT * 1.0001 && peak.isFinite, "limiter: peak \(peak) above \(LIMIT)")
    let q = UnsafeMutablePointer<Engine>.allocate(capacity: 1)
    q.initialize(to: Engine(inRate: rate, outRate: rate, inFrames: 32, outFrames: 32, level: 1, echo: 0))
    var maxErr: Float = 0
    off = 0
    for i in 0..<total { x[i] = Float(0.3 * sin(2 * Double.pi * 330 * Double(i) / rate)) }
    while off < total {
        let n = min(32, total - off)
        processBlock(q, x + off, L + off, R + off, n)
        for i in off..<(off + n) { maxErr = max(maxErr, abs(L[i] - x[i]), abs(R[i] - x[i])) }
        off += n
    }
    expect(maxErr < 1e-6, "limiter: touched a quiet signal (\(maxErr))")
    report["limiter"] = ["peak": Double(peak), "ceiling": Double(LIMIT), "quiet_error": Double(maxErr)]
    for p in [e, q] { p.pointee.free(); p.deinitialize(count: 1); p.deallocate() }
    x.deallocate(); L.deallocate(); R.deallocate()

    report["ok"] = ok
    if let data = try? JSONSerialization.data(withJSONObject: report), let s = String(data: data, encoding: .utf8) { print(s) }
    return ok
}

@main
struct PitchlineMonitor {
    static func main() {
        if CommandLine.arguments.contains("--selftest") { exit(selftest() ? 0 : 1) }
        if let k = CommandLine.arguments.firstIndex(of: "--probe-output"), k + 1 < CommandLine.arguments.count {
            let r = probeOutput(uid: CommandLine.arguments[k + 1], frames: 32)
            if let d = try? JSONSerialization.data(withJSONObject: r), let t = String(data: d, encoding: .utf8) { print(t) }
            exit(r["ok"] as? Bool == true ? 0 : 1)
        }
        // Device notifications (headphones unplugged, device lost) go to the main run loop by default, and
        // this thread sits in readLine: have the HAL use its own notification thread instead.
        var runLoop: CFRunLoop? = nil
        var rl = address(kAudioHardwarePropertyRunLoop)
        _ = withUnsafePointer(to: &runLoop) {
            AudioObjectSetPropertyData(SYSTEM, &rl, 0, nil, UInt32(MemoryLayout<CFRunLoop?>.size), $0)
        }
        let queue = DispatchQueue(label: "pitchline.monitor.control")
        let ctl = Controller(queue: queue)
        while let line = readLine() {
            let t = line.trimmingCharacters(in: .whitespaces)
            if !t.isEmpty { queue.sync { ctl.receive(t) } }
        }
        queue.sync { ctl.stop(nil) }   // EOF: the engine went away
        exit(0)
    }
}
