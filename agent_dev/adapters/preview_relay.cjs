// The capture browser's only way out (T-194 D2, D4, D7): a SOCKS5 relay inside the capture worker.
// The browser is started with this relay as its proxy and no name resolution of its own, so every
// TCP connection it makes (pages, WebSockets, redirects) comes here and is joined only when its
// host and port are exactly a registered origin. One check name is answered by the relay itself,
// and a UDP socket next to it tells whether the browser sends UDP outside the proxy.
'use strict';
const dgram = require('node:dgram');
const net = require('node:net');

const MAX_CONNECTIONS = 64;
const MAX_REFUSED = 100;
const MAX_HEAD = 8192;
const MAX_REQUEST = 600;  // a greeting and a CONNECT fit in far less
const HANDSHAKE_MS = 10000;  // a connection that stops before its CONNECT is closed (it would hold a place)

// Targets reported back as refused: loopback ones only (Chrome's own background connections to
// public hosts come here too and are not the page's doing, measured S1).
function loopback(host) {
  if (!/^[A-Za-z0-9.:\[\]-]{1,255}$/.test(host)) return false;  // host name characters only (never reported otherwise)
  const name = host.toLowerCase().replace(/\.$/, '');
  return /^127\./.test(name) || name === 'localhost' || name.endsWith('.localhost') || name === '0.0.0.0'
    || name === '::1' || name === '[::1]' || name.startsWith('::ffff:127.');
}

// T-194 D4: the check page. Three UDP tries, each in its own try/catch, then the end mark.
const checkPage = (T2, U) => `<!doctype html><meta charset=utf-8><link rel="icon" href="data:,"><body><p id=k>${T2}</p><script>
const U = ${U}; let wt = false;
const tries = [
  (async () => { try { const pc = new RTCPeerConnection({iceServers: [{urls: 'stun:127.0.0.1:' + U}]}); pc.createDataChannel('x');
    await pc.setLocalDescription(await pc.createOffer());
    await new Promise(r => { if (pc.iceGatheringState === 'complete') r(); pc.onicegatheringstatechange = () => pc.iceGatheringState === 'complete' && r(); }); } catch (e) {} })(),
  (async () => { try { const a = new RTCPeerConnection(), b = new RTCPeerConnection(); a.createDataChannel('x');
    await a.setLocalDescription(await a.createOffer()); await b.setRemoteDescription(a.localDescription);
    await b.setLocalDescription(await b.createAnswer()); await a.setRemoteDescription(b.localDescription);
    await a.addIceCandidate({candidate: 'candidate:1 1 udp 2122260223 127.0.0.1 ' + U + ' typ host generation 0', sdpMid: '0', sdpMLineIndex: 0});
    await new Promise(r => { a.oniceconnectionstatechange = () => ['failed', 'connected', 'completed', 'disconnected'].includes(a.iceConnectionState) && r(); }); } catch (e) {} })(),
  (async () => { try { const t = new WebTransport('https://127.0.0.1:' + U + '/'); wt = true; await t.ready; } catch (e) {} })(),
];
Promise.race([Promise.all(tries), new Promise(r => setTimeout(r, 3000))]).then(() =>
  fetch('/done?k=${T2}&sc=' + window.isSecureContext + '&wt=' + wt, {cache: 'no-store'}).catch(() => {}));
</script>`;

function reply(socket, code) {
  if (!socket.destroyed) socket.write(Buffer.from([5, code, 0, 1, 0, 0, 0, 0, 0, 0]));
}

// [command, host, port, length] of a whole CONNECT request, null while it is still incomplete.
function parseRequest(buffer) {
  if (buffer.length < 5) return null;
  if (buffer[0] !== 5) return {bad: true};
  const atyp = buffer[3];
  let host, start;
  if (atyp === 1) {
    if (buffer.length < 10) return null;
    host = [...buffer.subarray(4, 8)].join('.');
    start = 8;
  } else if (atyp === 3) {
    start = 5 + buffer[4];
    if (buffer.length < start + 2) return null;
    host = buffer.subarray(5, start).toString('latin1');
  } else if (atyp === 4) {
    if (buffer.length < 22) return null;
    const words = [];
    for (let i = 4; i < 20; i += 2) words.push(buffer.readUInt16BE(i).toString(16));
    host = '[' + words.join(':') + ']';
    start = 20;
  } else {
    return {bad: true};
  }
  return {command: buffer[1], atyp, host, port: buffer.readUInt16BE(start), length: start + 2};
}

// The first port of the screen range (the test block while tests run) that is free; a busy port
// moves on to the next one, any other failure is raised (T-194 D2, ui_ports.pick).
async function firstFree(ports, open) {
  for (const port of ports) {
    try {
      return await open(port);
    } catch (error) {
      if (error.code !== 'EADDRINUSE') throw error;
    }
  }
  throw Object.assign(new Error('no free port in the screen range'), {relayCode: 'no_port'});
}

const listenTcp = (server, port) => new Promise((resolve, reject) => {
  const failed = error => { server.off('listening', listening); reject(error); };
  const listening = () => { server.off('error', failed); resolve(port); };
  server.once('error', failed);
  server.once('listening', listening);
  server.listen({port, host: '127.0.0.1', exclusive: true});
});

const bindUdp = (onMessage, port) => new Promise((resolve, reject) => {
  const socket = dgram.createSocket('udp4');
  socket.once('error', error => { socket.close(); reject(error); });
  socket.bind({port, address: '127.0.0.1', exclusive: true}, () => {
    socket.removeAllListeners('error');
    socket.on('error', () => {});
    socket.on('message', onMessage);
    resolve(socket);
  });
});

// options: allowed ["host:port"], refused [port], block [port], check {name, page(udpPort) -> html}
async function startRelay({allowed, refused, block, check}) {
  const allowedSet = new Set(allowed);
  const refusedPorts = new Set(refused);
  const live = new Set();  // the browser's connections (the cap counts these)
  const upstreams = new Set();
  const refusedTargets = new Set();
  const served = {page: false, done: false};
  let datagrams = 0;
  let from = '';
  let markDone;
  const done = new Promise(resolve => { markDone = resolve; });

  const udp = await firstFree(block, port => bindUdp((message, sender) => {
    datagrams += 1;
    if (!from) from = sender.address === '127.0.0.1' ? 'loopback' : 'other';
  }, port));
  const udpPort = udp.address().port;
  const page = Buffer.from(check.page(udpPort), 'utf8');

  const refuse = (socket, code, request) => {
    if (request && request.host !== check.name && loopback(request.host) && refusedTargets.size < MAX_REFUSED) {
      refusedTargets.add(request.host + ':' + request.port);
    }
    reply(socket, code);
    socket.end();
  };

  const respond = (socket, status, type, body) => {
    const head = [`HTTP/1.1 ${status}`, `Content-Length: ${body.length}`, 'Cache-Control: no-store'];
    if (type) head.push('Content-Type: ' + type);
    socket.write(Buffer.concat([Buffer.from(head.join('\r\n') + '\r\n\r\n', 'latin1'), body]));
  };

  // The check name's tunnel: HTTP requests answered here, each path once (D4 step 2).
  const answerCheck = (socket, first) => {
    let buffer = first;
    const next = () => {
      while (!socket.destroyed) {
        const end = buffer.indexOf('\r\n\r\n');
        if (end < 0) {
          if (buffer.length > MAX_HEAD) socket.destroy();
          return;
        }
        if (served.page && served.done) {
          socket.destroy();
          return;
        }
        const line = buffer.subarray(0, end).toString('latin1').split('\r\n')[0].split(' ');
        buffer = buffer.subarray(end + 4);
        let target;
        try {
          target = new URL(line[1] || '', 'http://' + check.name);
        } catch {
          socket.destroy();
          return;
        }
        if (line[0] === 'GET' && target.pathname === '/' && !served.page) {
          served.page = true;
          respond(socket, '200 OK', 'text/html; charset=utf-8', page);
        } else if (line[0] === 'GET' && target.pathname === '/done' && !served.done) {
          served.done = true;
          respond(socket, '204 No Content', '', Buffer.alloc(0));
          markDone(Object.fromEntries(target.searchParams));
        } else {
          respond(socket, '404 Not Found', '', Buffer.alloc(0));  // not counted (a favicon, a repeat)
        }
      }
    };
    socket.on('data', chunk => { buffer = Buffer.concat([buffer, chunk]); next(); });
    next();
  };

  const join = (socket, request, rest) => {
    const upstream = net.connect({host: request.host, port: request.port});
    upstreams.add(upstream);
    upstream.on('close', () => { upstreams.delete(upstream); socket.destroy(); });
    socket.on('close', () => upstream.destroy());
    upstream.on('error', () => { if (!upstream.joined) reply(socket, 5); socket.destroy(); });
    upstream.once('connect', () => {
      upstream.joined = true;
      reply(socket, 0);
      if (rest.length) upstream.write(rest);
      socket.pipe(upstream);
      upstream.pipe(socket);
    });
  };

  const handle = (socket, request, rest) => {
    if (request.command !== 1) return refuse(socket, 7, null);  // BIND, UDP ASSOCIATE
    if (request.atyp === 4) return refuse(socket, 8, request);
    if (request.host === check.name && request.port === 80) {
      if (served.page && served.done) return refuse(socket, 2, request);
      reply(socket, 0);
      return answerCheck(socket, rest);
    }
    if (refusedPorts.has(request.port) || !allowedSet.has(request.host + ':' + request.port)) {
      return refuse(socket, 2, request);
    }
    return join(socket, request, rest);
  };

  const server = net.createServer(socket => {
    if (live.size >= MAX_CONNECTIONS) {
      socket.destroy();
      return;
    }
    live.add(socket);
    socket.on('close', () => live.delete(socket));
    socket.setTimeout(HANDSHAKE_MS, () => socket.destroy());
    socket.on('error', () => {});
    let buffer = Buffer.alloc(0);
    let greeted = false;
    const onData = chunk => {
      buffer = Buffer.concat([buffer, chunk]);
      if (buffer.length > MAX_REQUEST) return socket.destroy();
      if (!greeted) {
        if (buffer.length < 2) return;
        if (buffer[0] !== 5) return socket.destroy();
        const count = buffer[1];
        if (buffer.length < 2 + count) return;
        const methods = buffer.subarray(2, 2 + count);
        buffer = buffer.subarray(2 + count);
        if (!methods.includes(0)) {
          socket.end(Buffer.from([5, 0xff]));
          return;
        }
        socket.write(Buffer.from([5, 0]));
        greeted = true;
      }
      const request = parseRequest(buffer);
      if (!request) return;
      if (request.bad) return socket.destroy();
      socket.off('data', onData);
      socket.setTimeout(0);
      handle(socket, request, buffer.subarray(request.length));
    };
    socket.on('data', onData);
  });
  server.on('error', () => {});
  let port;
  try {
    port = await firstFree(block, candidate => listenTcp(server, candidate));
  } catch (error) {
    udp.close();
    throw error;
  }

  return {
    port,
    udpPort,
    done,
    datagrams: () => datagrams,
    from: () => from,
    refused: () => [...refusedTargets],
    close: () => {
      server.close();
      for (const socket of [...live, ...upstreams]) socket.destroy();
      udp.close();
    },
  };
}

module.exports = {checkPage, startRelay, loopback};
