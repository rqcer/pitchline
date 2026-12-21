// pitchline-asr: on-device word timings for a vocal track, using macOS's own speech recognition
// (Speech framework: SpeechAnalyzer + SpeechTranscriber, macOS 26 or later). Nothing leaves the Mac.
//
//   pitchline-asr [--locale en-US] [--allow-download] <audio file>   -> JSON {locale, words:[{w,s,e,c}]}
//   pitchline-asr [--locale en-US] [--allow-download] --check        -> JSON {locale, ready}
//
// Exit codes: 0 ok, 1 error, 2 speech recognition unavailable or language unsupported,
// 3 the language's speech model isn't on this Mac (Pitchline never downloads it by itself).
//
// Built by desktop/scripts/package.sh into backend/bin, or on first use by wordsync.py:
//   swiftc -O -parse-as-library -target arm64-apple-macos26.0 -o pitchline-asr pitchline-asr.swift

import AVFoundation
import CoreMedia
import Foundation
import Speech

struct Word: Encodable {
    let w: String
    let s: Double
    let e: Double
    let c: Double?
}

struct Output: Encodable {
    let locale: String
    let words: [Word]
}

struct Ready: Encodable {
    let locale: String
    let ready: Bool
}

func fail(_ code: Int32, _ message: String) -> Never {
    FileHandle.standardError.write(Data("pitchline-asr: \(message)\n".utf8))
    exit(code)
}

func emit<T: Encodable>(_ value: T) {
    let enc = JSONEncoder()
    enc.outputFormatting = [.withoutEscapingSlashes]
    guard let data = try? enc.encode(value) else { fail(1, "could not encode output") }
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write(Data("\n".utf8))
}

@main
struct PitchlineASR {
    static func main() async {
        var localeId = "en-US"
        var allowDownload = false
        var checkOnly = false
        var path: String?
        var args = Array(CommandLine.arguments.dropFirst())
        while !args.isEmpty {
            let a = args.removeFirst()
            switch a {
            case "--locale": localeId = args.isEmpty ? localeId : args.removeFirst()
            case "--allow-download": allowDownload = true
            case "--check": checkOnly = true
            default: path = a
            }
        }
        guard SpeechTranscriber.isAvailable else { fail(2, "on-device speech recognition isn't available on this Mac") }
        guard let locale = await SpeechTranscriber.supportedLocale(equivalentTo: Locale(identifier: localeId)) else {
            fail(2, "no on-device speech model for \(localeId)")
        }
        let transcriber = SpeechTranscriber(
            locale: locale, transcriptionOptions: [], reportingOptions: [],
            attributeOptions: [.audioTimeRange, .transcriptionConfidence])
        do {
            if let request = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
                if !allowDownload { fail(3, "the \(locale.identifier(.bcp47)) speech model isn't on this Mac") }
                try await request.downloadAndInstall()
            }
        } catch {
            fail(2, "speech model unavailable: \(error.localizedDescription)")
        }
        if checkOnly {
            emit(Ready(locale: locale.identifier(.bcp47), ready: true))
            return
        }
        guard let path else { fail(1, "no audio file given") }
        do {
            let file = try AVAudioFile(forReading: URL(fileURLWithPath: path))
            let analyzer = SpeechAnalyzer(modules: [transcriber])
            let collector = Task { () throws -> [Word] in
                var words: [Word] = []
                for try await result in transcriber.results {
                    let text = result.text
                    for run in text.runs {
                        guard let range = run.audioTimeRange else { continue }
                        let token = String(text[run.range].characters).trimmingCharacters(in: .whitespacesAndNewlines)
                        if token.isEmpty { continue }
                        let s = range.start.seconds, e = (range.start + range.duration).seconds
                        guard s.isFinite, e.isFinite else { continue }
                        words.append(Word(w: token, s: s, e: e, c: run.transcriptionConfidence))
                    }
                }
                return words
            }
            if let last = try await analyzer.analyzeSequence(from: file) {
                try await analyzer.finalizeAndFinish(through: last)
            } else {
                await analyzer.cancelAndFinishNow()
            }
            let words = try await collector.value.sorted { $0.s < $1.s }
            emit(Output(locale: locale.identifier(.bcp47), words: words))
        } catch {
            fail(1, "transcription failed: \(error.localizedDescription)")
        }
    }
}
