// Your high notes (the engine's highnotes.py, as profile.highnotes and GET /api/high): the words and
// geometry of the Profile's pitch strip, the key-ladder offer in practice, the "to spare" chip on song
// cards and the weekly passaggio song. Pure (no DOM), so tests can run it: node tests/highnotes.test.mjs
// A strip row is {midi, name, frames, notes, inTune, steady, held, meets, zone}; zone is
// comfort | edge | low | thin | none. A ladder is {status, current, rung0, offer, spare, topNote, text, ...}.

import { noteName } from './music.js';

const plural = (n, w) => `${n} ${w}${Math.abs(n) === 1 ? '' : 's'}`;
const sign = (n) => (n > 0 ? `+${n}` : `${n}`);

// One bar per semitone from your lowest to your highest solid note: height is the in-tune share; faint when
// there is little singing behind it.
export function stripBars(rows, shiftMidi = null) {
  const solid = (r) => r.zone !== 'thin' && r.zone !== 'none';
  const from = (rows || []).findIndex(solid);
  const to = (rows || []).findLastIndex(solid);
  // Trim the stray notes at either end (a mis-heard note below or above where you sing) so the bars stay readable.
  return (from < 0 ? [] : rows.slice(from, to + 1)).map((r) => ({
    midi: r.midi,
    label: r.name,
    height: r.inTune == null ? 0 : Math.max(2, Math.round(r.inTune)),
    zone: r.zone,
    shift: shiftMidi != null && r.midi === shiftMidi,
    meets: !!r.meets,
    faint: r.zone === 'thin' || r.zone === 'none',
    title: r.inTune == null ? `${r.name}: not sung yet`
      : `${r.name}: in tune ${Math.round(r.inTune)}% of the time over ${r.notes} note${r.notes === 1 ? '' : 's'} (${(r.frames / 100).toFixed(1)} s)`
        + (r.steady != null ? `; held notes steady ${Math.round(r.steady)}% (${r.held})` : '')
        + (r.zone === 'thin' ? '. Too little singing here to judge.' : ''),
  }));
}

export function edgeLine(high) {
  const c = high?.strip?.comfort;
  if (!c) return 'Sing a few more songs and I can show where you’re reliably in tune.';
  return `You’re reliably in tune (60% or more) from ${noteName(c[0], { octave: true })} up to ${noteName(c[1], { octave: true })}. Above that is your edge.`;
}

// The shift area, in words (or null: the data can't say yet, so say nothing).
export function shiftLine(high) {
  return high?.shift?.text || null;
}

// "N semitones to spare" on a song card: how far the song's top notes (its 90th-percentile note, in the key you'd
// sing it) sit under your comfortable edge + 1. Null when your edge isn't measured.
export function spareChip(ladder) {
  if (!ladder || ladder.spare == null) return null;
  const n = ladder.spare;
  const top = ladder.topNote ? ` Its top notes sit around ${ladder.topNote} in the key you’d sing it.` : '';
  if (n >= 1) return { kind: 'ok', text: `${plural(n, 'semitone')} to spare`, title: `Your top notes in this song sit ${plural(n, 'semitone')} under the top of your comfortable zone.${top}` };
  if (n === 0) return { kind: 'tight', text: 'Right at your edge', title: `This song’s top notes sit right at the top of your comfortable zone.${top}` };
  return { kind: 'over', text: `${plural(-n, 'semitone')} over`, title: `This song’s top notes sit ${plural(-n, 'semitone')} above your comfortable zone, so they’ll need light, narrow singing.${top}` };
}

// The offered key for the song you're practising, or null. Only while you're on the rung the offer is for.
export function ladderOffer(ladder, shift) {
  if (!ladder || ladder.status !== 'offer' || !ladder.offer) return null;
  if (shift !== ladder.current || ladder.offer.shift === shift) return null;
  return ladder.offer;
}

export function offerChipText(offer) {
  return `Ready for ${sign(offer.shift)}? One step closer to the original`;
}

// A line for the Profile's ladder list: where each song stands.
export function ladderRow(ladder, title) {
  if (!ladder) return null;
  const k = ladder.status;
  if (k === 'offer') return { kind: 'offer', title, text: `Ready to step to ${sign(ladder.offer.shift)}`, detail: ladder.text, shift: ladder.offer.shift };
  if (k === 'wait') return { kind: 'wait', title, text: 'Ready, one step a week', detail: ladder.text };
  if (k === 'capped') return { kind: 'capped', title, text: 'Right where it should be', detail: ladder.text };
  if (k === 'not-yet') return { kind: 'not-yet', title, text: 'Building', detail: ladder.text };
  return null;
}

// Ladder rows in the order worth reading: ready steps first, then the ones that are waiting, then those building.
export function ladderRows(ladders, titleOf, max = 5) {
  const order = { offer: 0, wait: 1, capped: 2, 'not-yet': 3 };
  return Object.values(ladders || {}).map((l) => ladderRow(l, titleOf(l.song_id))).filter(Boolean)
    .sort((a, b) => order[a.kind] - order[b.kind]).slice(0, max);
}

export function passaggioLine(p) {
  if (!p) return null;
  const k = p.shift === 0 ? 'the original key' : `${sign(p.shift)}`;
  const oct = p.octave < 0 ? ', an octave lower' : p.octave > 0 ? ', an octave higher' : '';
  const n = p.notes;
  return `${p.title} in ${k}${oct}: ${n === 1 ? 'one note crosses' : `${n} notes cross`} E4–F♯4 and the rest sits comfortably under them. Keep those notes light and narrow, never louder.`;
}
