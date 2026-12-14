// Runs the history window's real script (POPOVER_HTML + HISTORY_LIB in app/babel.py) in node
// against a small fake page, and fails on any runtime error. No browser needed:
//   node tests/popover_smoke_test.js
const fs = require('fs'), path = require('path'), vm = require('vm');
const src = fs.readFileSync(path.join(__dirname, '..', 'app', 'babel.py'), 'utf8');
const lib = src.match(/HISTORY_LIB = r"""<script>([\s\S]*?)<\/script>"""/)[1];
const pop = src.match(/POPOVER_HTML = r"""([\s\S]*?)"""/)[1];
const main = pop.match(/<script>([\s\S]*?)<\/script>/)[1];
let failed = 0;
const ok = (c, msg) => { console.log((c ? '  ok   ' : '  FAIL ') + msg); if (!c) failed++; };

// ---- a tiny DOM: enough for createElement/append/textContent/innerHTML/classList/events
class El {
  constructor(tag, id) { this.tagName = String(tag).toUpperCase(); this.id = id || ''; this.children = []; this._text = ''; this._html = '';
    this.dataset = {}; this.style = {}; this.listeners = {}; this.value = ''; this.hidden = false; this.disabled = false; this.checked = false;
    const cls = new Set(); this.classList = { add: (...c) => c.forEach(x => cls.add(x)), remove: (...c) => c.forEach(x => cls.delete(x)),
      toggle: (c, on) => { const v = on === undefined ? !cls.has(c) : !!on; v ? cls.add(c) : cls.delete(c); return v; }, contains: c => cls.has(c) };
    this._cls = cls; }
  set className(v) { this._cls.clear(); String(v).split(/\s+/).filter(Boolean).forEach(c => this._cls.add(c)); }
  get className() { return [...this._cls].join(' '); }
  set textContent(v) { this._text = String(v); this.children = []; this._html = ''; }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(''); }
  get innerText() { return this.textContent; }
  set innerHTML(v) { this._html = String(v); this.children = []; this._text = String(v).replace(/<[^>]+>/g, ''); }
  get innerHTML() { return this._html + this.children.map(c => '<' + c.tagName + '>' + c.textContent).join(''); }
  appendChild(c) { this.children.push(c); c.parentNode = this; return c; }
  append(...cs) { cs.forEach(c => typeof c === 'string' ? (this._text += c) : this.appendChild(c)); }
  remove() {}
  get firstChild() { return this.children[0] || (this._fc = this._fc || new El('div')); }
  get lastChild() { return this.children[this.children.length - 1] || (this._lc = this._lc || new El('div')); }
  addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); }
  set onclick(f) { this.addEventListener('click', f); }
  click() { (this.listeners.click || []).forEach(f => f({stopPropagation() {}, preventDefault() {}, target: this})); }
  fire(t, ev) { (this.listeners[t] || []).forEach(f => f(Object.assign({stopPropagation() {}, preventDefault() {}, target: this}, ev || {}))); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  querySelectorAll(sel) {
    const out = [], want = sel.match(/^\[data-a\]$/) ? (e => 'a' in e.dataset) : sel.startsWith('#') ? (e => e.id === sel.slice(1)) :
      sel.startsWith('.') ? (e => e.classList.contains(sel.slice(1))) : (e => e.tagName === sel.toUpperCase());
    const walk = e => { for (const c of e.children) { if (want(c)) out.push(c); walk(c); } };
    walk(this); return out; }
  focus() {} scrollIntoView() {} set scrollTop(v) {} get scrollTop() { return 0; }
}
function load(kind){
const ids = {};
const body = new El('body'); body.classList.add(kind);
const document = {
  body, createElement: t => new El(t), createRange: () => ({selectNodeContents() {}, collapse() {}}),
  getElementById: id => ids[id] || (ids[id] = new El(id === 'q' ? 'input' : 'div', id)),
  querySelectorAll: sel => body.querySelectorAll(sel).concat(Object.values(ids).filter(e => sel.startsWith('.') && e.classList.contains(sel.slice(1)))),
  addEventListener: (t, f) => { document['on_' + t] = f; },
};
const posted = [];
const window = { webkit: { messageHandlers: { bark: { postMessage: m => posted.push(m) } } } };
const errors = [];
const ctx = { document, window, getSelection: () => ({removeAllRanges() {}, addRange() {}}), console, setTimeout: (f, ms) => { if (!(ms > 100)) { try { f(); } catch (e) { errors.push(e); } } return 0; },   // short timers run at once, long ones never
  clearTimeout() {}, setInterval() { return 0; }, Date, Math, JSON, Object, Array, String, Number, Set, Map, RegExp, Intl };
vm.createContext(ctx);
try { vm.runInContext(lib + '\nthis.BabelHistory = BabelHistory;', ctx); vm.runInContext(main, ctx); }
catch (e) { ok(false, kind + ': the page script runs: ' + e.stack.split('\n').slice(0, 2).join(' ')); process.exit(1); }
ok(true, kind + ': the page script runs');
return {ids, body, document, posted, window, errors};
}
const run = (what, f) => { try { f(); ok(true, what); } catch (e) { ok(false, what + ': ' + e.stack.split('\n').slice(0, 3).join(' | ')); } };

// ---- what Babel pushes: status with every setting, and the history
const settings = {model: 'transcribe2', language: 'auto', transcript_mode: 'clean', device: 'auto', delivery: 'auto', insert_method: 'type',
  min_hold_seconds: 0.3, trailing_space: true, sounds: true, show_hud: true, show_in_dock: true, toast_seconds: 10, restore_clipboard: true,
  hotkey: {kind: 'mod', code: 63}, check_updates: true, spoken_commands: true, hands_free: 'double_tap', paste_last: 'ctrl_alt_v',
  keep_audio_days: 14, input_device: 'Old USB Mic', duck_volume: false,
  dictionary: [{heard: 'babble', write: 'Babel', added: '2026-12-09', learned: true}], snippets: [{say: 'my address', text: 'Musterstraße 1\n12345 Musterstadt'}]};
const status = {state: 'idle', text: 'Hold fn to dictate · GPU', login: true, access: true, settings, about: 'Babel 3.5',
  hotkey: {value: 'mod:63', name: 'fn (🌐)', short: 'fn', recording: false, error: ''},
  update: {version: '3.5', state: 'current', changes: [], supported: true}, audio: {files: 3, bytes: 3 * 1048576},
  devices: ['MacBook Pro Microphone', 'AirPods'], playing: null};
const history = [
  {id: 'a1', ts: '2026-12-08T09:00:00+01:00', text: 'Book the dentist', app: 'Notes', seconds: 2, delivered: 'type', audio: true},
  {id: 'a2', ts: '2026-12-09T10:00:00+01:00', text: 'Review the pull request <b>now</b>', app: 'Slack', seconds: 3, delivered: 'popup', alt: 'Review the PR now', alt_lang: 'en'},
  {id: 'a3', ts: '2026-12-09T11:00:00+01:00', text: '', app: 'Mail', seconds: 5, delivered: 'failed', failed: true, audio: true},
];

// ================= the menu bar popover: one long list
{
const {ids, posted, window, errors} = load('popover');
ok(posted.some(p => p.action === 'ready'), 'it tells Babel it is ready');

run('status and history arrive', () => window.barkUpdate({status, history}));
const list = ids.list;
const rows = list.querySelectorAll('.row');
ok(rows.length === 3, 'three rows, newest first (' + rows.length + ')');
ok(rows[0].classList.contains('failed') && rows[0].textContent.includes('Not transcribed'), 'a failed one says so');
ok(list.innerHTML.includes('&lt;b&gt;') || list.textContent.includes('<b>now</b>'), 'dictated text is never HTML');
ok(list.textContent.includes('Transcribed again (en)'), 'a second transcript is offered');
run('search', () => { ids.q.value = 'dentsit'; ids.q.fire('input'); });
ok(list.querySelectorAll('.row').length === 1 && ids.hint.innerHTML.includes('dentist'), 'a typo finds "dentist" and says so');
run('open a row, edit it, save', () => {
  const r = list.querySelectorAll('.row')[0]; r.click();
  const edit = r.querySelectorAll('.btn').find(b => b.textContent === 'Edit'); edit.click();
  const r2 = list.querySelectorAll('.row')[0]; const t = r2.querySelectorAll('.t')[0]; t.textContent = 'Book the dentistt';
  r2.querySelectorAll('.btn').find(b => b.textContent === 'Save').click();
});
ok(posted.some(p => p.action === 'edit' && p.id === 'a1' && p.text === 'Book the dentistt'), 'the edit is sent to Babel');
ok(list.textContent.includes('Always write “dentistt” instead of “dentist”?'), 'and it offers to remember the word');
run('add it to the Dictionary', () => list.querySelectorAll('.row')[0].querySelectorAll('.btn').find(b => b.textContent === 'Add to Dictionary').click());
ok(posted.some(p => p.action === 'addWord' && p.heard === 'dentist' && p.write === 'dentistt' && p.learned), 'addWord is sent');
run('play and transcribe again', () => {
  ids.q.value = ''; ids.q.fire('input');
  const r = list.querySelectorAll('.row').find(x => x.textContent.includes('Book the'));
  r.querySelectorAll('.btn').find(b => b.textContent === '▶ Play').click();
  const sel = r.querySelectorAll('select')[0]; sel.value = 'de'; sel.fire('change');
});
ok(posted.some(p => p.action === 'play' && p.id === 'a1') && posted.some(p => p.action === 'redo' && p.id === 'a1' && p.language === 'de'), 'play and redo are sent');
run('transcribe a failed one', () => list.querySelectorAll('.row')[0].querySelectorAll('.btn').find(b => b.textContent === 'Transcribe').click());
ok(posted.some(p => p.action === 'redo' && p.id === 'a3'), 'Transcribe is sent for a failed one');
run('transcribe one again', () => {
  const r = list.querySelectorAll('.row').find(x => x.textContent.includes('Book the'));
  r.querySelectorAll('.btn').find(b => b.textContent === 'Transcribe again').click();
});
ok(posted.some(p => p.action === 'redo' && p.id === 'a1' && !p.language), 'Transcribe again is sent (same language)');
run('delete needs two clicks', () => {
  const del = list.querySelectorAll('.row')[0].querySelectorAll('.btn').find(b => b.textContent === 'Delete');
  del.click(); del.click();
});
ok(posted.some(p => p.action === 'delete' && p.id === 'a3'), 'delete is sent after the second click');
run('playing state', () => window.barkUpdate({status: Object.assign({}, status, {playing: 'a1'})}));
ok(list.textContent.includes('■ Stop'), 'a playing recording shows Stop');
// settings
ok(errors.length === 0, 'no errors in timers' + (errors.length ? ': ' + errors[0].stack : ''));
}

// ================= the window: calendar and stats, one day at a time
{
const {ids, body, document, posted, window, errors} = load('window');
const pad = n => String(n).padStart(2, '0'), key = d => d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
const ago = (days, h) => { const d = new Date(); d.setHours(h, 0, 0, 0); d.setDate(d.getDate() - days); return d; };
const iso = d => key(d) + 'T' + pad(d.getHours()) + ':00:00';
const today = key(new Date()), yday = key(ago(1, 9));
const hist = [
  {id: 'w1', ts: iso(ago(40, 9)), text: 'Old note about the dentist', app: 'Notes', bundle: 'com.apple.Notes', seconds: 3, delivered: 'type'},
  {id: 'w2', ts: iso(ago(1, 9)), text: 'Yesterday I called the dentist', app: 'Notes', seconds: 3, delivered: 'type'},
  {id: 'w3', ts: iso(ago(0, 0)), text: 'Can you take a look at the pull request', app: 'Slack', bundle: 'com.tinyspeck.slackmacgap', seconds: 4, delivered: 'type'},
  {id: 'w4', ts: iso(ago(0, 1)), text: 'Bin in zehn Minuten da', app: 'WhatsApp', seconds: 2, delivered: 'popup'},
];
const keydown = k => document.on_keydown({key: k, target: body, preventDefault() {}, metaKey: false, ctrlKey: false, altKey: false});
const head = () => ids.dayhead.textContent, rowsNow = () => ids.list.querySelectorAll('.row');
run('window: status and history arrive', () => window.barkUpdate({status, history: hist}));
ok(rowsNow().length === 2 && head().includes('2 dictations') && head().includes('Today'), 'it opens on today: ' + head());
ok(rowsNow()[0].textContent.includes('WhatsApp') && rowsNow()[0].textContent.includes('5 words') && rowsNow()[0].textContent.includes('not typed'), 'a row says app, time, words');
const todayCell = ids.cal.querySelectorAll('.d').find(c => c.textContent === String(new Date().getDate()));
ok(todayCell && todayCell.classList.contains('today') && todayCell.classList.contains('sel') && /\bl[1-4]\b/.test(todayCell.className), 'today is marked, selected and shaded in the calendar');
ok(ids.tiles.children.length === 6 && ids.tiles.textContent.includes('longest streak') && ids.tiles.textContent.includes('saved vs. typing'), 'six stat tiles');
ok(ids.topApps.children.length >= 1 && ids.topApps.textContent.includes('%'), 'top apps with shares');
ok(['All', 'Not typed', 'Notes', 'Slack', 'WhatsApp'].every(x => ids.chips.textContent.includes(x)), 'filter chips: ' + ids.chips.textContent);
ok(posted.some(p => p.action === 'appIcons' && p.apps.some(a => a.app === 'Slack' && a.bundle === 'com.tinyspeck.slackmacgap')), 'it asks Babel for the app icons');
run('icons arrive', () => window.barkUpdate({icons: {Slack: 'data:image/png;base64,AAAA', WhatsApp: null}}));
ok(rowsNow().some(r => r.querySelectorAll('img').length === 1), 'Slack gets its icon, the others a letter');
run('← goes to the day before', () => keydown('ArrowLeft'));
ok(rowsNow().length === 1 && rowsNow()[0].textContent.includes('Yesterday I called') && head().includes('1 dictation'), 'yesterday is shown: ' + head());
run('← again skips the empty days', () => keydown('ArrowLeft'));
ok(rowsNow().length === 1 && rowsNow()[0].textContent.includes('Old note'), 'the day 40 days ago is next');
run('T goes back to today', () => keydown('t'));
ok(rowsNow().length === 2, 'today again');
run('search every day', () => { ids.q.value = 'dentsit'; ids.q.fire('input'); });
ok(head().includes('All days') && rowsNow().length === 2 && ids.list.querySelectorAll('.day').length === 2, 'two matches on two days: ' + head());
ok(ids.cal.className.includes('searching'), 'the calendar shows the days with matches');
ok(ids.hint.innerHTML.includes('dentist'), 'and says it took the typo for "dentist"');
run('click a day heading', () => ids.list.querySelectorAll('.day')[0].click());
ok(rowsNow().length === 1 && head().includes('1 match') && head().includes('All days'), 'only that day: ' + head());
run('Esc clears the search', () => keydown('Escape'));
ok(rowsNow().length === 1 && !head().includes('All days'), 'back to that day, whole');
run('the Slack chip', () => { keydown('t'); ids.chips.children.find(c => c.textContent === 'Slack').click(); });
ok(head().includes('All days') && rowsNow().length === 1 && rowsNow()[0].textContent.includes('pull request'), 'only Slack dictations');
run('Esc clears the filter', () => keydown('Escape'));
ok(rowsNow().length === 2 && !head().includes('All days'), 'every app again');
run('Copy day', () => ids.dayhead.children.find(c => c.textContent === 'Copy day').click());
const copied = posted.filter(p => p.action === 'copy').pop();
ok(copied && /00:00 · Slack\nCan you take a look/.test(copied.text) && copied.text.indexOf('Slack') < copied.text.indexOf('WhatsApp'), 'the day is copied, oldest first');
const more = () => ids.dayhead.children.find(c => c.tagName === 'SELECT');
run('export this day', () => { const m = more(); m.value = 'day'; m.fire('change'); });
ok(posted.some(p => p.action === 'export' && p.scope === 'day:' + today), 'export of the day is sent');
run('export the month', () => { const m = more(); m.value = 'month'; m.fire('change'); });
ok(posted.some(p => p.action === 'export' && p.scope === 'month:' + today.slice(0, 7)), 'export of the month is sent');
run('delete the day asks first', () => { const m = more(); m.value = 'del'; m.fire('change'); });
const conf = ids.list.querySelectorAll('.confirm')[0];
ok(conf && conf.textContent.includes('Delete all 2 dictations'), 'it asks before deleting the day');
run('and deletes', () => conf.querySelectorAll('.btn').find(b => b.textContent === 'Delete').click());
ok(posted.some(p => p.action === 'deleteDay' && p.day === today), 'deleteDay is sent');
run('year view', () => ids.calTitle.click());
ok(ids.cal.className.startsWith('yr') && ids.cal.querySelectorAll('.mm').length === 12, 'twelve months');
run('a month in the year view', () => ids.cal.querySelectorAll('.mm')[0].children[0].click());
ok(ids.cal.className.startsWith('cal') && ids.calTitle.textContent.includes(String(new Date().getFullYear())), 'back to a month: ' + ids.calTitle.textContent);
run('next month and a future day', () => { for (let i = 0; i < 13; i++) ids.calNext.click(); ids.cal.querySelectorAll('.d')[10].click(); });
ok(ids.list.textContent.includes('hasn’t happened yet'), 'a future day says so');
run('a new dictation while browsing', () => window.barkUpdate({history: hist.concat([{id: 'w5', ts: iso(ago(0, 2)), text: 'More', app: 'Slack', seconds: 1, delivered: 'type'}])}));
ok(ids.list.textContent.includes('hasn’t happened yet'), 'it stays on the day you picked');
// meetings: a live one in the bar, a saved one in the history with speakers you can rename
const mt = {id: 'm1', ts: iso(ago(0, 3)), kind: 'meeting', app: 'Zoom', title: 'Zoom call', seconds: 2520, delivered: 'meeting', audio: true,
  text: 'You: Morning!\nAnna: Design is done.\nSpeaker 2: One bug left.', speakers: {you: 'You', S1: 'Anna', S2: 'Speaker 2'}, speakers_state: 'done',
  turns: [{s: 'you', t: 0, e: 3, x: 'Morning!'}, {s: 'S1', t: 4, e: 9, x: 'Design is done.'}, {s: 'S2', t: 10, e: 14, x: 'One bug left.'}]};
run('a meeting in the history', () => { window.barkUpdate({history: hist.concat([mt])}); keydown('t'); });
const mrow = rowsNow().find(r => r.classList.contains('meeting'));
ok(mrow && mrow.textContent.includes('Zoom call') && mrow.textContent.includes('Anna') && mrow.textContent.includes('Design is done.'), 'a meeting shows who said what');
ok(mrow && mrow.querySelectorAll('.turn').length === 3, 'one line per turn');
run('rename a speaker', () => {
  const chip = rowsNow().find(r => r.classList.contains('meeting')).querySelectorAll('button').find(b => b.textContent.startsWith('Speaker 2'));
  chip.click();
  const inp = rowsNow().find(r => r.classList.contains('meeting')).querySelectorAll('input')[0];
  inp.value = 'Ben'; inp.fire('keydown', {key: 'Enter'});
});
ok(posted.some(p => p.action === 'renameSpeaker' && p.id === 'm1' && p.key === 'S2' && p.name === 'Ben'), 'renaming is sent to Babel');
ok(!ids.tiles.textContent.includes('2,5') && ids.tiles.children.length === 6, 'meetings stay out of the typing stats');
run('a meeting is running', () => window.barkUpdate({status: Object.assign({}, status, {meetings: true,
  meeting: {id: 'm2', app: 'Teams', title: 'Teams call', seconds: 75, stopping: false, speakers: {you: 'You', others: 'Others'},
            turns: [{s: 'others', t: 1, e: 4, x: 'Can you hear me?'}]}})}));
ok(ids.meetBar.classList.contains('show') && ids.meetText.textContent.includes('Teams call · 1:15'), 'the bar shows it with its time: ' + ids.meetText.textContent);
ok(ids.meetLive.textContent.includes('Can you hear me?'), 'and what was said last');
ok(ids.meetBtn.hidden, 'no second "Meeting" button while one runs');
run('Stop', () => ids.meetStop.click());
ok(posted.some(p => p.action === 'meetingStop'), 'Stop is sent');
run('the meeting is over', () => window.barkUpdate({status: Object.assign({}, status, {meetings: true, meeting: null})}));
ok(!ids.meetBar.classList.contains('show') && !ids.meetBtn.hidden, 'the bar goes, the Meeting button is back');
run('Meeting button', () => ids.meetBtn.click());
ok(posted.some(p => p.action === 'meetingStart'), 'it starts a meeting transcript');
run('settings view', () => window.barkUpdate({view: 'settings'}));
ok(posted.some(p => p.action === 'devices'), 'opening Settings asks for the microphones');
const dev = ids.devSel;
ok(dev.children.map(o => o.textContent).join('|') === 'The Mac’s default|MacBook Pro Microphone|AirPods|Old USB Mic (not connected)' && dev.value === 'Old USB Mic',
   'microphones listed, a missing one marked');
ok(ids.audioUsage.textContent === '3 recordings, 3 MB', 'recordings: count and size');
ok(ids.dictionaryList.textContent.includes('babble→Babellearned'), 'the Dictionary is listed');
ok(ids.snippetsList.textContent.includes('my address'), 'Snippets are listed');
run('remove a dictionary word', () => ids.dictionaryList.querySelectorAll('.x')[0].click());
ok(posted.some(p => p.action === 'set' && p.key === 'dictionary' && Array.isArray(p.value) && p.value.length === 0), 'the new list is saved');
ok(errors.length === 0, 'no errors in timers' + (errors.length ? ': ' + errors[0].stack : ''));
}
console.log(failed ? failed + ' FAILED' : 'all passed');
process.exit(failed ? 1 : 0);
