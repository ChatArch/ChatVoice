const { test } = require('node:test');
const { harness, json, assert } = require('./nonbrowser_harness.cjs');

function guestApp() {
  const app = harness();
  app.respond = async url => { if (url === '/api/heartbeat') return json({ ok: true }); throw new Error(`Unexpected request ${url}`); };
  return app;
}
const isHome = app => app.element('recorder-shell').classList.contains('home');
const storedMeetings = app => app.stores.get('meetings') ? app.stores.get('meetings').size : 0;

test('Entering lands on the home screen and creates no meeting', async () => {
  const app = guestApp();
  await app.run("activateStorageMode('guest')");
  assert.equal(app.run('activeMeetingId'), null);
  assert.equal(isHome(app), true);
  assert.equal(storedMeetings(app), 0, 'entry must not save an empty meeting');
  assert.ok(app.element('home-new-meeting'), 'home offers 新建会议');
});

test('Only 新建会议 opens a meeting', async () => {
  const app = guestApp();
  await app.run("activateStorageMode('guest')");
  await app.element('home-new-meeting').click();
  await app.settle(() => app.run('activeMeetingId') !== null);
  assert.equal(isHome(app), false);
  assert.equal(storedMeetings(app), 1);
});

test('Coming back shows home with recent meetings instead of reopening one', async () => {
  const app = guestApp();
  await app.run("activateStorageMode('guest')");
  await app.run('createNewMeeting()');
  app.element('meeting-title').value = '周会';
  await app.element('meeting-title').dispatch('input');
  await app.run('saveActiveMeeting()');
  const id = app.run('activeMeetingId');
  await app.run("activateStorageMode('guest')");
  assert.equal(app.run('activeMeetingId'), null);
  assert.equal(isHome(app), true);
  assert.match(app.element('meeting-home-recent').innerHTML, /周会/);
  assert.match(app.element('meeting-home-recent').innerHTML, new RegExp(`data-meeting-id="${id}"`));
  await app.run(`openMeeting(${JSON.stringify(id)})`);
  assert.equal(isHome(app), false);
  assert.equal(app.element('meeting-title').value, '周会');
});

test('Deleting the open meeting goes home and does not create a replacement', async () => {
  const app = guestApp();
  await app.run("activateStorageMode('guest')");
  await app.run('createNewMeeting()');
  const id = app.run('activeMeetingId');
  assert.equal(storedMeetings(app), 1);
  await app.run(`deleteMeetingRecord(${JSON.stringify(id)})`);
  assert.equal(app.run('activeMeetingId'), null);
  assert.equal(isHome(app), true);
  assert.equal(storedMeetings(app), 0, 'nothing reappears in the list after deleting');
  assert.doesNotMatch(app.element('meeting-groups').innerHTML, /data-meeting-id=/);
});
