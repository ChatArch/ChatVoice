"""Exercise optional local ASR in the actual browser controller, without a network or GPU."""
from pathlib import Path
import subprocess


def test_resource_guide_and_optional_asr():
    root = Path(__file__).resolve().parents[1]
    source = (root / "src/chatvoice/web/static/index.html").read_text(encoding="utf-8")
    settings = source.split('<dialog id="settings-dialog">', 1)[1].split("</dialog>", 1)[0]
    assert "资源与依赖" in settings
    assert "https://arch.gh.wzhecnu.cn/ChatVoice/resources/" in settings
    assert "CHATVOICE_" not in settings
    script = r"""
const { harness, assert, json } = require('./tests/nonbrowser_harness.cjs');
const key = 'speakr.asr.channel.v1';
async function page({saved, defaultId, actual, devices}) {
  const app = harness();
  if (saved) app.localValues.set(key, saved);
  app.run("storageMode='account'; authUser={id:'test'}; csrfToken='csrf'; resetSession({persist:false})");
  const channels = {auto:{}, 'volcengine-plan':{}};
  devices.forEach(d => channels['funasr-' + d] = {});
  const asr = {status:actual ? 'ready' : 'unavailable', local_devices:devices};
  app.respond = async url => {
    if (url === '/api/status?models=0') return json({asr_health:asr});
    if (url === '/api/heartbeat') return json({ok:true,asr});
    if (url === '/api/asr/channels') return json({default:defaultId,channels});
    if (url === '/api/channels') return json({
      capabilities:[{id:'asr',label:'转写'}],
      channels:[{capability:'asr', id:'funasr-gpu', label:'本地 GPU', configured:true}]
    });
    if (url.startsWith('/api/asr/health?')) return json({actual});
    throw Error('unexpected request');
  };
  await app.run('refreshStatus()');
  assert.ok(!app.element('asr-channel').options.some(o => o.value === 'funasr-gpu'));
  assert.doesNotMatch(app.element('model-channels').innerHTML, /本地 GPU/);
  return app;
}
(async () => {
  const old = await page({saved:'funasr-gpu', defaultId:'auto', actual:'volcengine-plan', devices:['cpu']});
  assert.equal(old.element('asr-channel').value, 'auto');
  assert.equal(old.element('asr-selection-notice').hidden, false);
  assert.equal(old.localValues.get(key), 'funasr-gpu');
  await old.element('record-toggle').click();
  await old.run("importMeetingAudio({name:'fixture.wav',size:42,type:'audio/wav'})");
  assert.equal(old.sockets.length, 0);
  assert.equal(old.tracks.length, 0);
  assert.ok(!old.requests.some(r => r.method === 'POST'));
  await old.element('confirm-asr-selection').click();
  assert.equal(old.run('canUseAsrSelection()'), true);
  assert.equal(old.localValues.get(key), 'auto');

  const cpu = await page({defaultId:'funasr-gpu', actual:'funasr-cpu', devices:['cpu']});
  assert.equal(cpu.element('asr-selection-notice').hidden, false);
  cpu.element('asr-channel').value = 'funasr-cpu';
  await cpu.element('asr-channel').dispatch('change');
  assert.equal(cpu.localValues.get(key), 'funasr-cpu');
  assert.equal(cpu.element('asr-selection-notice').hidden, true);

  const off = await page({defaultId:'auto', actual:null, devices:[]});
  assert.equal(off.element('service-state').querySelector('span').textContent, '网站在线');
  assert.match(off.element('asr-route-status').textContent, /不可用/);
  assert.match(off.element('asr-health-status-list').innerHTML, /本地识别未启用/);
  assert.equal(off.run('canUseAsrSelection()'), false);
  const respond = off.respond;
  off.respond = async url => url.startsWith('/api/asr/health?')
    ? json({actual:'volcengine-plan'}) : respond(url);
  await off.run('refreshHeartbeat()');
  assert.equal(off.run('canUseAsrSelection()'), true);
  assert.ok(!off.requests.some(r => r.method === 'POST'));
  console.log('PASS');
})().catch(e => {console.error(e); process.exitCode = 1});
"""
    result = subprocess.run(["node", "-e", script], cwd=root, text=True, capture_output=True, timeout=10)
    assert result.returncode == 0 and "PASS" in result.stdout, result.stderr
