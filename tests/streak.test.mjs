// review6: the Progress page's day streak (ui.js dayStreak). Run: node tests/streak.test.mjs
import assert from 'node:assert/strict';
import { dayStreak } from '../web/js/ui.js';

const at = (y, m, d, hh = 12) => new Date(y, m - 1, d, hh).getTime() / 1000;
const now = new Date(2026, 11, 19, 8, 30); // a morning, before today's first take

// Sang the last three days but not yet today: still a 3-day streak (it used to say 0).
assert.equal(dayStreak([at(2026, 12, 16), at(2026, 12, 17), at(2026, 12, 18, 23)], now), 3);
// Today counts once you sing, with several takes on one day counted once.
assert.equal(dayStreak([at(2026, 12, 17), at(2026, 12, 18), at(2026, 12, 19, 7), at(2026, 12, 19, 8)], now), 3);
// A missed day breaks it; nothing yesterday or today is 0.
assert.equal(dayStreak([at(2026, 12, 15), at(2026, 12, 17), at(2026, 12, 18)], now), 2);
assert.equal(dayStreak([at(2026, 12, 16), at(2026, 12, 17)], now), 0);
assert.equal(dayStreak([], now), 0);
// Across a DST change (US spring forward, 8 March 2026): calendar days, each counted once.
assert.equal(dayStreak([at(2026, 3, 7), at(2026, 3, 8, 3), at(2026, 3, 9)], new Date(2026, 2, 9, 20)), 3);
console.log('streak tests passed');
