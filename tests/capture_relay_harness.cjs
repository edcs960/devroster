// The capture relay alone, for tests/test_capture_relay.py (T-194 7.3): one JSON line of options
// in, its ports out; then each "state" line answers what the relay recorded. Ends with stdin.
'use strict';
const path = require('node:path');
const readline = require('node:readline');
const {startRelay} = require(path.join(__dirname, '..', 'agent_dev', 'adapters', 'preview_relay.cjs'));

const lines = readline.createInterface({input: process.stdin});
let relay;
let mark = null;
lines.on('line', async line => {
  if (relay) {
    if (line === 'state') console.log(JSON.stringify({refused: relay.refused(), done: mark, datagrams: relay.datagrams()}));
    return;
  }
  const options = JSON.parse(line);
  try {
    relay = await startRelay({allowed: options.allowed, refused: options.refused, block: options.block,
      check: {name: options.check_name, page: udp => `<p id=k>${options.token}</p><p id=u>${udp}</p>`}});
  } catch (error) {
    console.log(JSON.stringify({error: error.relayCode || 'other'}));
    lines.close();
    return;
  }
  relay.done.then(value => { mark = value; });
  console.log(JSON.stringify({port: relay.port, udp: relay.udpPort}));
});
lines.on('close', () => { if (relay) relay.close(); });
