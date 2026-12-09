// The history's search, calendar and stats (HISTORY_LIB in app/babel.py), run in node:
//   node tests/history_lib_test.js
const fs = require('fs'), path = require('path');
const src = fs.readFileSync(path.join(__dirname, '..', 'app', 'babel.py'), 'utf8');
const m = src.match(/HISTORY_LIB = r"""<script>([\s\S]*?)<\/script>"""/);
if (!m) { console.log('  FAIL HISTORY_LIB not found'); process.exit(1); }
const H = new Function('module', m[1] + '\nreturn BabelHistory;')({});
let failed = 0;
const ok = (c, msg) => { console.log((c ? '  ok   ' : '  FAIL ') + msg); if (!c) failed++; };
const E = (ts, text, app, extra) => Object.assign({id: ts + text.length, ts, text, app, seconds: text.split(' ').length / 2.5, delivered: 'type'}, extra || {});
const data = [
  E('2026-12-01T09:00:00+01:00', 'Book the dentist for next week', 'Notes'),
  E('2026-12-02T10:00:00+01:00', 'Can you review the pull request before lunch?', 'Slack'),
  E('2026-12-02T11:00:00+01:00', 'The heating is broken again, I called the landlord', 'Mail'),
  E('2026-12-03T12:00:00+01:00', 'Ich freue mich über die Fotos', 'WhatsApp', {delivered: 'popup'}),
  E('2026-12-05T08:00:00+01:00', 'Heating works now. Straße repaired.', 'Messages'),
  E('2026-12-06T08:00:00+01:00', 'Review notes: the pull-request needs tests', 'Slack'),
];
const idx = H.index(data);
const q = (s, f) => H.search(idx, s, f).rows.map(e => e.text.slice(0, 12));
ok(idx.days.join() === '2026-12-01,2026-12-02,2026-12-03,2026-12-05,2026-12-06', 'days with dictations, in order');
ok(q('dentist').length === 1 && q('dent').length === 1, 'a word, or the start of one');
ok(q('DENTIST')[0] === 'Book the den', 'case doesn\'t matter');
ok(q('review pull').length === 2, 'all words must match, in any order');
ok(q('pull review')[0] === 'Review notes', 'newest first');
ok(q('"pull request"').length === 1, '"exact phrase" (the hyphenated one is a different phrase)');
ok(q('heating -landlord').length === 1 && q('heating -landlord')[0] === 'Heating work', '-word excludes');
ok(q('heating -"called the landlord"').length === 1, '-"phrase" excludes');
ok(q('app:slack').length === 2 && q('app:sl review').length === 2 && q('app:mail review').length === 0, 'app: filter (start of the name)');
ok(q('uber').length === 1 && q('über').length === 1, 'accents ignored both ways');
ok(q('strasse').length === 1 && q('straße').length === 1, 'ß = ss');
const fz = H.search(idx, 'dentsit');
ok(fz.rows.length === 1 && fz.fuzzy.dentsit && fz.fuzzy.dentsit.includes('dentist'), 'a typo (swapped letters) finds near matches, and says which');
ok(H.search(idx, 'lanldord').rows.length === 1, 'two-letter typo in a long word');
ok(q('xyzzy').length === 0 && q('fot').length === 1, 'no match: nothing; short words aren\'t fuzzed');
ok(q('', {app: 'Slack'}).length === 2 && q('', {notTyped: true}).length === 1, 'chips: app and not typed');
ok(q('', {day: '2026-12-02'}).length === 2, 'one day');
const hits = H.search(idx, 'heating').hits;
ok(hits.get('2026-12-02') === 1 && hits.get('2026-12-05') === 1 && hits.size === 2, 'hits per day for the calendar');
ok(H.highlight('Heating works now.', H.search(idx, 'heat')) === '<mark>Heat</mark>ing works now.', 'highlights the matching start');
ok(H.highlight('Ich freue mich über <b>', H.search(idx, 'uber')) === 'Ich freue mich <mark>über</mark> &lt;b&gt;', 'highlights accented words, escapes HTML');
ok(H.highlight('Straße repaired', H.search(idx, 'strasse')) === '<mark>Straße</mark> repaired', 'highlight survives ß -> ss');
ok(H.highlight('Can you review the pull request', H.search(idx, '"pull request"')) === 'Can you review the <mark>pull request</mark>', 'highlights phrases');
const st = H.stats(idx, '2026-12-01', '2026-12-31');
ok(st.count === 6 && st.words === 41 && st.streak === 3, 'stats: dictations, words, longest streak of days (' + st.words + ', ' + st.streak + ')');
ok(st.apps[0].app === 'Slack' && Math.abs(st.saved - (41 / 40 - st.minutes)) < 1e-9 && st.wpm === Math.round(41 / (40 / 2.5 / 60)), 'stats: top app, time saved, speaking speed');
ok(H.stats(idx, '2026-12-05', '2026-12-05').count === 1, 'stats for one day');
const g = H.monthGrid(2026, 11);
ok(g.length === 5 && g[0][0] === null && g[0][1] === '2026-12-01' && g[4][3] === '2026-12-31', 'December 2026 grid, Monday first');
ok(H.monthGrid(2027, 1).length === 4 && H.monthGrid(2026, 1).length === 5, 'February 2027 fits in 4 weeks, February 2026 needs 5');
ok(H.stepDay(idx, '2026-12-03', 1) === '2026-12-05' && H.stepDay(idx, '2026-12-03', -1) === '2026-12-02' && H.stepDay(idx, '2026-12-06', 1) === null, 'previous / next day with dictations');
ok(H.heat(idx, '2026-12-02') === 1 && H.heat(idx, '2026-12-04') === 0 && H.heat(idx, '2026-12-01') > 0.5, 'day shading');
const lo = (a, b) => JSON.stringify(H.learnOffer(a, b));
ok(lo('Ask lena sch midt about it.', 'Ask Lena Schmidt about it.') === '{"from":"lena sch midt","to":"Lena Schmidt"}', 'learn: a misheard name');
ok(lo('I use babble daily', 'I use Babel daily') === '{"from":"babble","to":"Babel"}', 'learn: a misheard word');
ok(lo('call the dentist', 'call the doctor') === 'null', 'no offer for a rewrite');
ok(lo('same text', 'same text') === 'null' && lo('a b c d e f', 'x y z w v u') === 'null', 'no offer when nothing or too much changed');
ok(H.dayText([data[1], data[2]]).includes('Slack\nCan you review') && H.dayText([data[1], data[2]]).includes('\n\n'), 'copy a day as text');
// speed: a year of heavy use (20,000 dictations) and five years (100,000)
const words = 'the a heating landlord review pull request dentist meeting tomorrow lunch coffee build test deploy ship notes email'.split(' ');
function make(n){
  const out = [];
  for (let i = 0; i < n; i++) {
    const k = 8 + (i % 25), t = []; for (let j = 0; j < k; j++) t.push(words[(i * 7 + j * 13) % words.length] + (j % 9 === 0 ? 'x' + (i % 5000) : ''));
    out.push({id: 'b' + n + '-' + i, ts: H.keyOf(new Date(2024, 0, 1 + Math.floor(i / 90))) + 'T10:00:00+01:00', text: t.join(' '),
              app: ['Slack', 'Mail', 'Notes'][i % 3], seconds: k / 2.5, delivered: 'type'});
  }
  return out;
}
const QUERIES = ['review', 'pull request', '"pull request"', 'heating -landlord', 'dentsit', 'app:slack lunch', 'x4321'];
for (const [n, limit] of [[20000, 50], [100000, 150]]) {
  const list = make(n);
  H.index(list); let t0 = Date.now(); const bidx = H.index(list); const again = Date.now() - t0;
  for (const s of QUERIES) H.search(bidx, s);          // warm up
  let worst = 0;
  // each query's best of 5 runs: a busy machine slows single runs, not the code
  for (const s of QUERIES) {
    let best = Infinity;
    for (let r = 0; r < 5; r++) { t0 = Date.now(); H.search(bidx, s); best = Math.min(best, Date.now() - t0); }
    worst = Math.max(worst, best);
  }
  ok(worst < limit, `${n.toLocaleString('en')} dictations: worst search ${worst} ms (limit ${limit}), re-index after a new dictation ${again} ms`);
}
console.log(failed ? failed + ' FAILED' : 'all passed');
process.exit(failed ? 1 : 0);
