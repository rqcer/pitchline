// Audio devices: listing them, finding a saved choice again, and spotting a mic's own headphone jack.

const baseName = (s) => String(s || '').replace(/^(default|communications)\s*-\s*/i, '')
  .replace(/\s*\([^)]*\)\s*$/, '').trim().toLowerCase();

/** Real devices of one kind ('audioinput' or 'audiooutput'), without the "Default" aliases. */
export async function listDevices(kind) {
  try {
    return (await navigator.mediaDevices.enumerateDevices())
      .filter((d) => d.kind === kind && d.deviceId && d.deviceId !== 'default' && d.deviceId !== 'communications');
  } catch {
    return [];
  }
}

/** The device the Mac currently uses by default for this kind, if the browser says. */
export async function defaultDevice(kind) {
  try {
    const all = await navigator.mediaDevices.enumerateDevices();
    const alias = all.find((d) => d.kind === kind && d.deviceId === 'default');
    if (!alias) return null;
    const real = all.filter((d) => d.kind === kind && d.deviceId !== 'default' && d.deviceId !== 'communications');
    return real.find((d) => d.groupId && d.groupId === alias.groupId)
      || real.find((d) => baseName(d.label) === baseName(alias.label)) || null;
  } catch {
    return null;
  }
}

/** Find a saved output again: by id, or by name if the id changed (re-plugged, new install). */
export async function findOutput(id, label) {
  if (!id && !label) return null;
  const outs = await listDevices('audiooutput');
  return outs.find((d) => d.deviceId === id) || (label ? outs.find((d) => baseName(d.label) === baseName(label)) : null) || null;
}

/** True when two devices are the same piece of hardware (e.g. a USB mic's input and its headphone jack). */
export function sameHardware(a, b) {
  if (!a || !b) return false;
  if (a.groupId && b.groupId && a.groupId === b.groupId) return true;
  return !!a.label && !!b.label && baseName(a.label) === baseName(b.label);
}
