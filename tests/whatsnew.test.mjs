import assert from 'node:assert/strict';
import { shouldShowWhatsNew, WHATSNEW_VERSION, WHATSNEW_ITEMS } from '../web/js/whatsnew.js';
assert.equal(shouldShowWhatsNew(null), true);
assert.equal(shouldShowWhatsNew(WHATSNEW_VERSION), false);
assert.equal(shouldShowWhatsNew('2026-12-01'), true);
assert.equal(shouldShowWhatsNew('2026-12-18b', '2027-01-01'), true);
assert.ok(WHATSNEW_ITEMS.length >= 4 && WHATSNEW_ITEMS.length <= 6);
console.log('whatsnew ok');
