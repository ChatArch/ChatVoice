"""Run the studio controller against synthetic responses, without model access."""

from pathlib import Path
import subprocess


def test_private_teoread_studio():
    root = Path(__file__).resolve().parents[1]
    script = r"""
const { harness, assert, audio, json, deferred } = require('./tests/nonbrowser_harness.cjs');
const direct = '?area=studio&mode=teoread';
const access = () => json({enabled:true, voice:'我的声音', max_chars:100});
function studio() {
  const app = harness();
  app.run(`renderAudioChannels({default_channel:'cloud', channels:[
    {id:'cloud',capability:'tts',provider:'Cloud',selectable:true,voices:[{id:'one'},{id:'two'}]}
  ]})`);
  app.element('tts-text').value = '普通草稿';
  return app;
}
function login(app) {
  app.run("storageMode='account';authUser={id:'one'};csrfToken='csrf';updateAccountUi()");
}
function logout(app) {
  app.run("storageMode='guest';authUser=null;csrfToken='';updateAccountUi()");
}
async function enter(app) {
  login(app);
  app.context.location.search = direct;
  app.respond = async () => access();
  app.run('openRequestedArea()');
  await app.settle(() => !app.element('teoread-panel').hidden);
}
(async () => {
  const guest = studio();
  guest.context.location.search = direct;
  guest.run("storageMode='guest';updateAccountUi();switchProductView('studio')");
  assert.equal(guest.element('studio-modes').hidden,true);
  assert.equal(guest.element('teoread-panel').hidden,true);
  assert.equal(guest.requests.length,0);
  const moves=[];
  guest.context.location.assign = url => moves.push(url);
  await guest.run('openSharedLogin()');
  assert.deepEqual(moves,['/login?next='+encodeURIComponent('/'+direct)]);

  const blocked = studio();
  login(blocked);
  blocked.context.location.search = direct;
  blocked.respond = async()=> json({enabled:false});
  blocked.run('openRequestedArea()');
  await blocked.settle(()=>blocked.element('studio-access-message').textContent.includes('无法'));
  assert.equal(blocked.element('studio-modes').hidden,true);
  assert.equal(blocked.element('teoread-panel').hidden,true);
  assert.equal(blocked.element('standard-panel').hidden,true);
  await blocked.run("synthesizeVoice();generateComparison()");
  assert.equal(blocked.requests.length,1);
  await blocked.element('studio-use-standard').click();
  assert.equal(blocked.element('standard-panel').hidden,false);

  const app = studio();
  await enter(app);
  assert.equal(app.requests[0].url,'/api/teoread');
  assert.equal(app.requests[0].cache,'no-store');
  assert.equal(app.element('teoread-voice').textContent,'我的声音');
  assert.equal(app.element('studio-compare').hidden,true);
  assert.equal(app.element('standard-panel').hidden,true);
  assert.equal(app.element('teoread-literary').getAttribute('aria-pressed'),'true');
  assert.equal(app.element('teoread-text').maxLength,100);
  await app.element('teoread-example').click();
  assert.match(app.element('teoread-text').value,/天气/);
  await app.run('generateComparison()');
  assert.equal(app.requests.length,1);
  app.respond = async () => audio('test','audio/wav');
  await app.element('synthesize-voice').click();
  const req=app.requests.at(-1);
  assert.equal(req.url,'/api/teoread');
  assert.equal(req.headers['X-CSRF-Token'],'csrf');
  assert.equal(req.redirect,'error');
  assert.deepEqual(JSON.parse(req.body),{mode:'literary',text:app.element('teoread-text').value,save:false});
  assert.equal(app.element('result-player').hidden,false);
  await app.element('download-voice').click();
  assert.match(app.downloads[0].download,/teoread-literary\.wav$/);
  await app.element('teoread-colloquial').click();
  assert.match(app.element('teoread-text').value,/食饭/);
  app.element('teoread-text').value='秘密草稿';
  await app.element('teoread-text').dispatch('input');
  assert.equal(app.element('teoread-count').textContent,'4');
  app.element('save-output').checked=true;
  app.respond=async()=>{const r=audio('test','audio/wav');r.headers.get=n=>n==='X-Audio-Id'?'id':null;return r;};
  await app.element('synthesize-voice').click();
  assert.deepEqual(JSON.parse(app.requests.at(-1).body),{mode:'colloquial',text:'秘密草稿',save:true});
  assert.equal(app.element('save-output').checked,false);
  assert.match(app.element('toast').textContent,/已保存/);
  const previous=app.run('ttsAudioUrl');
  await app.element('standard-mode').click();
  assert.equal(app.element('tts-text').value,'普通草稿');
  assert.equal(app.element('studio-compare').hidden,false);
  assert.ok(app.revoked.includes(previous));
  await app.element('teoread-mode').click();
  assert.equal(app.element('teoread-text').value,'秘密草稿');
  const result = deferred();
  app.respond=async()=>result.promise;
  const work=app.element('synthesize-voice').click();
  await app.settle(()=>app.requests.length===4);
  logout(app);
  assert.ok(app.requests.at(-1).signal.aborted);
  result.resolve(audio('test','audio/wav'));
  await work;
  assert.equal(app.run('ttsAudioUrl'),null);
  assert.equal(app.element('result-player').hidden,true);
  assert.equal(app.element('teoread-text').value,'');
  assert.equal(app.element('teoread-voice').textContent,'');
  assert.equal(app.element('studio-modes').hidden,true);

  const race=studio(), wait=deferred();
  login(race);
  race.respond=async()=>wait.promise;
  race.run("switchProductView('studio')");
  const previousRequest=race.requests[0];
  logout(race);
  race.respond=async()=>json({enabled:false});
  login(race);
  wait.resolve(access());
  await new Promise(resolve=>setImmediate(resolve));
  assert.ok(previousRequest);
  assert.equal(race.element('studio-modes').hidden,true);
  assert.equal(race.element('teoread-panel').hidden,true);

  const failure=studio();
  await enter(failure);
  await failure.element('teoread-example').click();
  failure.respond=async()=>json({detail:'暂停服务'},503);
  await failure.element('synthesize-voice').click();
  assert.match(failure.element('result-empty').textContent,/暂停服务/);
  assert.deepEqual(failure.requests.map(x=>x.url),['/api/teoread','/api/teoread']);
  console.log('PASS');
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", script], cwd=root, text=True, capture_output=True, timeout=10)
    assert result.returncode == 0 and "PASS" in result.stdout, result.stderr
