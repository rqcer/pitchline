// "What's new" card: shown until dismissed. Bump WHATSNEW_VERSION to show a new card after an update.
export const WHATSNEW_VERSION = '2026-12-19c';
export const WHATSNEW_KEY = 'pitchline.whatsnew';

export const WHATSNEW_ITEMS = [
  ['Today\u2019s session.', ' One button at the top of the Library and the Coach walks you through about half an hour: a warm-up and two drills, a break, then your due spots, a song spot with Fade the line, one full run with the line hidden, and a summary.'],
  ['The Coach page', ' has a daily routine for your weak spots, \u201cToday\u2019s spots\u201d that bring back the places you missed on a spaced schedule, a count of your singing minutes, and a 5-minute Skill check against published studies of singers.'],
  ['Hear yourself at your best.', ' \u201cHear it in tune\u201d plays a take with each note moved onto the melody (or use it as the guide vocal), and \u201cYour best version\u201d on the Progress page stitches your best take of every line over the music.'],
  ['Hide the pitch line', ' to train your own ear: press B for Notes only or Blind. In loops, \u201cFade the line\u201d hides it every third pass, and for good after 3 clean passes.'],
  ['On your Profile:', ' a map of your jumps with practice ladders, where your voice changes gear, and a key ladder that steps songs back toward their original key as your top notes improve.'],
  ['After each take:', ' long notes get a drift line that shows whether they sink or creep up, and a new card lists the places where you sing the same different note in every take, with a button to loop them with the original singer. The live pitch line also matches the precise re-measure 97% of the time now (was 89%), and lyric words no longer flash past.'],
];

export function shouldShowWhatsNew(stored, version = WHATSNEW_VERSION) { return stored !== version; }
