const { harness, json, assert } = require('./nonbrowser_harness.cjs');

async function main() {
  const app = harness();
  app.run("storageMode = 'account'; authUser = {id: 'offline'}; csrfToken = 'csrf';");
  const scopes = app.document.querySelectorAll('[name="api-token-scope"]');
  assert.equal(scopes.length, 10);
  assert.deepEqual(scopes.filter(input => input.checked).map(input => input.value), ['read:meetings', 'read:conversations']);
  let sent;
  app.respond = async (url, options) => {
    assert.equal(url, '/api/tokens');
    if (options.method === 'POST') {
      assert.equal(options.headers['X-CSRF-Token'], 'csrf');
      sent = JSON.parse(options.body);
      return json({token: 'cv_synthetic-one-time-token'});
    }
    return json({tokens: []});
  };
  scopes.forEach(input => { input.checked = ['speech:generate', 'voices:read'].includes(input.value); });
  await app.run('createApiToken()');
  assert.deepEqual(sent.scopes, ['speech:generate', 'voices:read']);
  assert.equal(app.element('api-token-output').textContent, 'cv_synthetic-one-time-token');
  app.run('closeTokenCreatePopover()');
  assert.equal(app.element('api-token-output').textContent, '');
  const before = app.requests.length;
  scopes.forEach(input => { input.checked = false; });
  await app.run('createApiToken()');
  assert.equal(app.requests.length, before, 'empty scope never reaches the API');
  assert.match(app.element('api-token-message').textContent, /至少选择/);
  console.log('PASS speech token UI scopes and one-time secret');
}
main().catch(error => { console.error(error); process.exitCode = 1; });
