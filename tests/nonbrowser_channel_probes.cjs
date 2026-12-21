const {test} = require('node:test');
const {harness, json, deferred, assert} = require('./nonbrowser_harness.cjs');

const channels = {
  capabilities:[{id:'asr',label:'语音识别'}],
  channels:[
    {id:'doubao-web',capability:'asr',label:'豆包网页',configured:true,kind:'api',probe_requires_confirmation:true},
    {id:'api-server',capability:'asr',label:'HTTP ASR',configured:false,health:{state:'unconfigured'}},
    {id:'funasr-cpu',capability:'asr',label:'本地 CPU',configured:true,kind:'local',probe_requires_confirmation:false},
  ],
};
function render(app) {
  app.run('renderModelChannels(' + JSON.stringify(channels) + ')');
}
function action(app,id) {
  const button=app.document.createElement('button');
  button.setAttribute('data-probe-channel',id);
  return app.element('model-channels').dispatch('click',{target:button});
}
test('Only configured channels in signed-in settings get probes, external tests require confirmation', async()=>{
  const app=harness();
  render(app);
  assert.doesNotMatch(app.element('model-channels').innerHTML,/data-probe-channel/);
  app.run("storageMode='account';csrfToken='csrf';authUser={id:'example'};confirm=()=>false");
  render(app);
  assert.match(app.element('model-channels').innerHTML,/data-probe-channel="doubao-web"/);
  assert.doesNotMatch(app.element('model-channels').innerHTML,/data-probe-channel="api-server"/);
  await action(app,'doubao-web');
  assert.equal(app.requests.length,0);
});
test('A double click sends one check and retains the current choice through failure and retry',async()=>{
  const app=harness(), gate=deferred();
  app.run("storageMode='account';csrfToken='csrf';authUser={id:'example'}");
  app.element('asr-channel').value='funasr-cpu';
  render(app);
  app.respond = async (url,options) => {
    if(url.includes('/api/asr/health?')) return json({actual:'funasr-cpu'});
    assert.equal(url,'/api/channels/doubao-web/probe?confirm=true');
    assert.equal(options.headers['X-CSRF-Token'],'csrf');
    assert.equal(options.body,undefined);
    return gate.promise;
  };
  const pending=action(app,'doubao-web');
  await action(app,'doubao-web');
  assert.equal(app.requests.length,1);
  assert.match(app.element('model-channels').innerHTML,/检测中/);
  gate.resolve(json({id:'doubao-web',health:{state:'failed',reason:'entitlement'}}));
  await pending;
  assert.match(app.element('model-channels').innerHTML,/套餐/);
  assert.equal(app.element('asr-channel').value,'funasr-cpu');
  assert.equal(app.tracks.length,0);
  app.respond=async()=>json({},429);
  await action(app,'doubao-web');
  assert.match(app.element('model-channels').innerHTML,/一分钟/);
  assert.doesNotMatch(app.element('model-channels').innerHTML,/检测中/);
  assert.equal(app.timers.size,0);
});
test('The selector excludes unavailable settings without silently changing a saved preference',async()=>{
  const app=harness();
  app.localValues.set('speakr.asr.channel.v1','api-server');
  app.respond=async url=>{
    if(url==='/api/channels')return json(channels);
    if(url==='/api/asr/channels')return json({default:'funasr-cpu',channels:{auto:{},'funasr-cpu':{},'stub-local':{},
      'api-server':{status:'needs-config'},'volcengine-plan':{user_audio_allowed:false},'doubao-web':{}}});
    if(url.includes('/api/asr/health?'))return json({actual:'funasr-cpu'});
    return json({});
  };
  await app.run('refreshStatus()');
  assert.deepEqual(app.element('asr-channel').options.map(o=>o.value),['auto','funasr-cpu','doubao-web']);
  assert.equal(app.element('asr-selection-notice').hidden,false);
  assert.match(app.element('model-channels').innerHTML,/未配置/);
  assert.match(app.element('asr-route-status').textContent,/调试兜底/);
});
test('Local-first migration is one-time, respects a later explicit CPU choice, and preserves a live fallback',async()=>{
  const app=harness();
  const key='speakr.asr.channel.v1';
  app.localValues.set(key,'funasr-cpu');
  let plan=false;
  app.respond=async url=>{
    if(url==='/api/channels')return json(channels);
    if(url==='/api/asr/channels')return json({default:'auto',channels:{auto:{},'funasr-cpu':{},
      'api-server':{engine:'qwen3-asr',status:'ready'},'volcengine-plan':{user_audio_allowed:plan}}});
    if(url.includes('/api/asr/health?'))return json({actual:plan?'volcengine-plan':'api-server'});
    return json({});
  };
  await app.run('refreshStatus()');
  assert.equal(app.element('asr-channel').value,'auto');
  assert.match(app.element('asr-route-status').textContent,/Qwen3-ASR.*3–7 秒/);
  assert.equal(app.element('asr-selection-notice').hidden,true);
  app.run("recorderState='recording';handleAsrEvent({demo_event:'asr.stream.started',selected_channel:'auto',channel:'funasr-cpu',fallback_reason:'timeout'})");
  await app.run('refreshAsrRouteStatus()');
  assert.match(app.element('asr-route-status').textContent,/CPU.*超时/);
  app.run("++activeAsrSessionToken; recorderState='ended'");
  plan=true;
  await app.run('refreshStatus()');
  assert.equal(app.element('asr-selection-notice').hidden,false);
  assert.match(app.element('asr-route-status').textContent,/待确认/);
  assert.equal(app.run('canUseAsrSelection()'),false);
  app.element('asr-channel').value='funasr-cpu';
  await app.element('asr-channel').dispatch('change');
  plan=false;
  await app.run('refreshStatus()');
  assert.equal(app.element('asr-channel').value,'funasr-cpu');
  assert.equal(app.element('asr-selection-notice').hidden,true);
});
test('Failure of aggregate status does not block the independent recognition catalog',async()=>{
  const app=harness();
  app.respond=async url=>{
    if(url==='/api/status?models=0')return json({},503);
    if(url==='/api/asr/channels')return json({default:'funasr-cpu',channels:{'funasr-cpu':{}}});
    if(url.includes('/api/asr/health?'))return json({actual:'funasr-cpu'});
    return json({});
  };
  await app.run('refreshStatus()');
  assert.equal(app.element('asr-channel').value,'funasr-cpu');
  assert.equal(app.run('canUseAsrSelection()'),true);
  assert.match(app.element('asr-route-status').textContent,/本地 CPU/);
});
