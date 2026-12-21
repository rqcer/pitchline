// "Your best version": plain wording for the card (no DOM, no network; tests/besttake.test.mjs).

// Line numbers as a short phrase: "lines 3, 7 and 12", "lines 2-5 and 9", "6 lines (1-4 and 2 more)".
export function lineList(idx, max = 8) {
  const n = idx.map((i) => i + 1).sort((a, b) => a - b);
  if (!n.length) return '';
  const runs = [];
  for (const v of n) {
    const last = runs[runs.length - 1];
    if (last && v === last[1] + 1) last[1] = v; else runs.push([v, v]);
  }
  const txt = (r) => (r[0] === r[1] ? `${r[0]}` : r[1] === r[0] + 1 ? `${r[0]}, ${r[1]}` : `${r[0]}-${r[1]}`);
  const shown = runs.slice(0, max).map(txt);
  const rest = n.length - runs.slice(0, max).reduce((s, r) => s + (r[1] - r[0] + 1), 0);
  if (rest > 0) return `lines ${shown.join(', ')} and ${rest} more`;
  if (shown.length === 1) return n.length === 1 ? `line ${shown[0]}` : `lines ${shown[0]}`;
  return `lines ${shown.slice(0, -1).join(', ')} and ${shown[shown.length - 1]}`;
}

// The version to show first: the one with the most lines sung (the engine sorts them that way).
export function describe(v) {
  const takes = v.contributors.length;
  const out = {
    summary: `${v.lines_sung} of ${v.lines_total} lines, from ${takes} take${takes === 1 ? '' : 's'}`,
    unsung: v.unsung.length ? `Not sung yet: ${lineList(v.unsung)}` : null,
    action: 'play',
    note: null,
  };
  const busy = v.job && v.job.status === 'building';
  if (busy) { out.action = 'building'; out.note = 'Putting your best lines together…'; }
  else if (v.status === 'none') { out.action = 'build'; out.note = 'Not put together yet.'; }
  else if (v.status === 'stale') { out.action = 'update'; out.note = 'A newer take changes this. Update to include it.'; }
  if (v.job && v.job.status === 'error') out.note = `Could not build it: ${v.job.error || 'unknown error'}`;
  return out;
}
