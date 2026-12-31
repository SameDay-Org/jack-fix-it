// The web tour's host guard, proven in a real browser: nothing the browser does reaches a
// host that is not allowed. Run with `node --test` from scripts/demo (docs/demo-video.md).
//
// Two servers on this machine. The tour's pages come from `localhost`, the one allowed host
// here. The other host is the same machine under another name, 127.0.0.1: it is reachable (the
// last test shows it), so whenever it gets no connection, the guard is what kept the browser
// away. It counts TCP connections, not only requests: "nothing reached it" means not even a
// handshake.
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import dgram from "node:dgram";
import dns from "node:dns";
import { existsSync } from "node:fs";
import http from "node:http";
import net from "node:net";
import { networkInterfaces, tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";
import {
  allowedHosts,
  guardContext,
  isElsewhere,
  launchGuarded,
  permits,
  startGuard,
  tunnelTarget,
} from "./tour-guard.mjs";

// Playwright itself sends loopback through a proxy unless this is set. The tour must not lean
// on that default: with it switched off, only the guard's own launch options keep 127.0.0.1
// behind the proxy.
process.env.PLAYWRIGHT_DISABLE_FORCED_CHROMIUM_PROXIED_LOOPBACK = "1";
const CHANNEL = process.env.DEMO_BROWSER_CHANNEL ?? "msedge";
const HERE = dirname(fileURLToPath(import.meta.url));
const CANARY = "demo-only-canary";
const REDIRECTS = [301, 302, 303, 307, 308];
const PIXEL = Buffer.from("R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==", "base64");

const listen = (server, host) =>
  new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, host, resolve);
  });
// Where the servers that stand for the allowed host listen: the guards' own address, and the
// first one a guard tries for `localhost`. The system gives each port number once per
// address, so on one address no guard can get a number these servers hold. Listening on the
// NAME `localhost` put them on [::1] where that comes first; a guard that then got the same
// number on 127.0.0.1 answered in the server's place, with its own "Bad Request" (#1002: once
// in CI, 6 times in 60,000 requests when looped). The pages are still asked for by the name.
const ALLOWED_ADDRESS = "127.0.0.1";

// ---- The other host: whatever arrives is a leak. ----
const leaks = { connections: 0, requests: [] };
const other = http.createServer(async (request, response) => {
  let body = "";
  for await (const chunk of request) body += chunk;
  leaks.requests.push({ method: request.method, path: request.url, canary: body.includes(CANARY) });
  response.writeHead(200, { "content-type": "text/html" }).end("<h1>the other host</h1>");
});
other.on("connection", () => (leaks.connections += 1));
other.on("upgrade", (_request, socket) => socket.destroy());

// ---- The allowed host: pages that try every way out. ----
let elsewhere; // http://127.0.0.1:<port>, set once the other host listens
const html = (body) => `<!doctype html><title>tour guard</title>${body}`;
const PAGES = {
  "/page": () => html('<h1>allowed page</h1><img id="pixel" src="/pixel">'),
  "/sub": () =>
    html(
      `<h1>subresources</h1><img src="${elsewhere}/pixel"><script src="${elsewhere}/x.js"></script>` +
        `<link rel="stylesheet" href="${elsewhere}/x.css">` +
        `<script>fetch("${elsewhere}/fetch", { method: "POST", body: "${CANARY}" }).catch(() => {});</script>`,
    ),
  "/frame": () => html(`<h1>frame</h1><iframe src="${elsewhere}/framed"></iframe>`),
  "/socket": () =>
    html(
      `<h1>socket</h1><script>try { new WebSocket("${elsewhere.replace("http", "ws")}/ws"); } catch {}</script>`,
    ),
  "/script": () => html(`<script>location.href = "${elsewhere}/scripted";</script>`),
};
const form = (action) =>
  html(
    `<form method="post" action="${action}"><input name="password" value="${CANARY}">` +
      "<button>Sign in</button></form>",
  );
const allowed = http.createServer((request, response) => {
  const { pathname } = new URL(request.url, "http://localhost");
  const [, kind, status] = pathname.split("/");
  if (kind === "redirect") {
    // To the other host, with the status asked for: 307 and 308 carry a POST's body along.
    response.writeHead(Number(status), { location: `${elsewhere}/receive` }).end();
  } else if (kind === "form") {
    response.writeHead(200, { "content-type": "text/html" }).end(form(`/redirect/${status}`));
  } else if (pathname === "/hop") {
    response.writeHead(302, { location: "/redirect/307" }).end();
  } else if (pathname === "/stay-form") {
    response.writeHead(200, { "content-type": "text/html" }).end(form("/stay"));
  } else if (pathname === "/stay") {
    response.writeHead(303, { location: "/page" }).end();
  } else if (pathname === "/pixel") {
    response.writeHead(200, { "content-type": "image/gif" }).end(PIXEL);
  } else if (pathname in PAGES) {
    response.writeHead(200, { "content-type": "text/html" }).end(PAGES[pathname]());
  } else {
    response.writeHead(404).end();
  }
});

let origin;
let guard;
let browser;
before(async () => {
  await listen(other, "127.0.0.1");
  elsewhere = `http://127.0.0.1:${other.address().port}`;
  await listen(allowed, ALLOWED_ADDRESS);
  origin = `http://localhost:${allowed.address().port}`;
  guard = await startGuard(new Set(["localhost"]));
  browser = await launchGuarded(chromium, guard, { channel: CHANNEL, headless: true });
});
after(async () => {
  await browser?.close();
  await guard?.close();
  for (const server of [allowed, other]) {
    server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
  }
});

/** A fresh page, with the leak counters and the guard's list emptied. */
async function fresh() {
  leaks.connections = 0;
  leaks.requests.length = 0;
  guard.refused.length = 0;
  const context = await browser.newContext();
  return { context, page: await context.newPage() };
}

/** Lets anything that slipped out arrive, then: no connection, no request, and a refusal. */
async function nothingReachedTheOtherHost(page) {
  await page.waitForTimeout(500);
  assert.deepEqual(leaks.requests, []);
  assert.equal(leaks.connections, 0);
  assert.ok(guard.refused.includes("127.0.0.1"), "the guard refused the other host");
}

test("a navigation to another host gets the guard's refusal, not the host", async () => {
  const { context, page } = await fresh();
  const response = await page.goto(`${elsewhere}/direct`);
  assert.equal(response.status(), 403);
  await nothingReachedTheOtherHost(page);
  await context.close();
});

for (const status of REDIRECTS) {
  test(`a ${status} from an allowed page to another host is not followed (GET)`, async () => {
    const { context, page } = await fresh();
    const response = await page.goto(`${origin}/redirect/${status}`);
    assert.equal(response.status(), 403);
    await nothingReachedTheOtherHost(page);
    await context.close();
  });

  test(`a ${status} does not carry a posted form to another host`, async () => {
    const { context, page } = await fresh();
    await page.goto(`${origin}/form/${status}`);
    await page.locator("button").click();
    await page.waitForLoadState();
    await nothingReachedTheOtherHost(page);
    await context.close();
  });
}

test("a redirect chain is checked at every hop, not only the first", async () => {
  const { context, page } = await fresh();
  await page.goto(`${origin}/hop`);
  await nothingReachedTheOtherHost(page);
  await context.close();
});

test("an image, a script, a stylesheet and a fetch to another host are refused", async () => {
  const { context, page } = await fresh();
  await page.goto(`${origin}/sub`);
  await nothingReachedTheOtherHost(page);
  await context.close();
});

test("a frame of another host is refused", async () => {
  const { context, page } = await fresh();
  await page.goto(`${origin}/frame`);
  await nothingReachedTheOtherHost(page);
  await context.close();
});

test("a websocket to another host is refused", async () => {
  const { context, page } = await fresh();
  await page.goto(`${origin}/socket`);
  await nothingReachedTheOtherHost(page);
  await context.close();
});

test("a script that sends the page to another host is refused", async () => {
  const { context, page } = await fresh();
  await page.goto(`${origin}/script`).catch(() => {});
  await nothingReachedTheOtherHost(page);
  await context.close();
});

test("the allowed host works: a page, its image, a posted form and its redirect", async () => {
  const { context, page } = await fresh();
  await page.goto(`${origin}/page`);
  assert.equal(await page.locator("h1").textContent(), "allowed page");
  assert.ok(await page.locator("#pixel").evaluate((image) => image.complete && image.naturalWidth));
  await page.goto(`${origin}/stay-form`);
  await page.locator("button").click();
  await page.waitForURL(`${origin}/page`);
  // The browser's own background calls (updates, telemetry) are refused too, so the list is
  // not empty; nothing here asked for the other host.
  assert.ok(!guard.refused.includes("127.0.0.1"));
  assert.equal(leaks.connections, 0);
  await context.close();
});

test("with the other host allowed, the same form does reach it: the guard is what stops it", async () => {
  const open = await startGuard(new Set(["localhost", "127.0.0.1"]));
  const unguarded = await launchGuarded(chromium, open, { channel: CHANNEL, headless: true });
  try {
    leaks.connections = 0;
    leaks.requests.length = 0;
    const page = await unguarded.newPage();
    await page.goto(`${origin}/form/307`);
    await page.locator("button").click();
    await page.waitForURL(`${elsewhere}/receive`);
    // The posted form, canary included (the browser may then ask that host for its icon).
    const posted = leaks.requests.filter((hit) => hit.method === "POST");
    assert.deepEqual(posted, [{ method: "POST", path: "/receive", canary: true }]);
  } finally {
    await unguarded.close();
    await open.close();
  }
});

/** Sends `lines` to the guard on a raw connection, then resets it (as a browser may). */
function sendAndReset(lines) {
  const { port } = new URL(guard.url);
  return new Promise((resolve) => {
    const socket = net.connect(Number(port), "127.0.0.1", () => {
      socket.write(lines);
      setTimeout(() => {
        socket.resetAndDestroy();
        resolve();
      }, 100);
    });
    socket.on("error", () => {});
  });
}

test("a reset or malformed connection ends that connection, never the guard", async () => {
  // A refused tunnel the browser resets; a tunnel to a malformed authority; a request cut off
  // half way; an allowed tunnel reset before it opens.
  const CRLF = "\r\n";
  await sendAndReset(
    ["CONNECT blocked.example:443 HTTP/1.1", "Host: blocked.example:443", "", ""].join(CRLF),
  );
  await sendAndReset(["CONNECT [::bad HTTP/1.1", "Host: x", "", ""].join(CRLF));
  await sendAndReset([`GET ${origin}/page HTTP/1.1`, "Host: localhost", ""].join(CRLF));
  await sendAndReset([`CONNECT localhost:${new URL(origin).port} HTTP/1.1`, "", ""].join(CRLF));
  const { context, page } = await fresh();
  await page.goto(`${origin}/page`);
  assert.equal(await page.locator("h1").textContent(), "allowed page");
  await context.close();
});

test("the tour's own hosts are this machine and the named staging host", () => {
  assert.deepEqual([...allowedHosts(undefined)], ["localhost", "127.0.0.1"]);
  assert.deepEqual(
    [...allowedHosts("staging.example")],
    ["localhost", "127.0.0.1", "staging.example"],
  );
});

test("the tour refuses another base host, or an unknown scene, before it starts", () => {
  const out = join(tmpdir(), `tour-guard-test-${process.pid}`);
  const run = (...args) =>
    spawnSync(process.execPath, [join(HERE, "web-tour.mjs"), "--out", out, ...args], {
      encoding: "utf8",
      env: { ...process.env, DEMO_STAGING_HOST: "" },
    });
  const production = run("--base", "https://jackfixit.com");
  assert.equal(production.status, 2);
  assert.match(production.stderr, /refusing: jackfixit\.com/);
  const unknown = run("--base", "http://localhost:3000", "--scenes", "nope");
  assert.equal(unknown.status, 2);
  // Names every object inherits are not scenes either.
  const inherited = run("--base", "http://localhost:3000", "--scenes", "toString,constructor");
  assert.equal(inherited.status, 2);
  assert.match(inherited.stderr, /unknown scene\(s\): toString, constructor/);
  const file = run("--base", "file:///C:/");
  assert.equal(file.status, 2);
  assert.equal(existsSync(out), false);
});

// ---- What the adversarial review found (2026-11-20), each closed and proven here. ----

/** A UDP socket on the other host's address: counts every datagram that reaches it. */
async function udpSink() {
  const socket = dgram.createSocket("udp4");
  const sink = { datagrams: 0, close: () => new Promise((resolve) => socket.close(resolve)) };
  socket.on("message", () => (sink.datagrams += 1));
  await new Promise((resolve) => socket.bind(0, "127.0.0.1", resolve));
  sink.port = socket.address().port;
  return sink;
}

/** A page's script that points WebRTC at host:port every way it can: a STUN server, a TURN
 * server over UDP, and a remote ICE candidate (connectivity checks carry the page's data). */
const webrtcTowards = (host, port) => `
  (async () => {
    const pc = new RTCPeerConnection({
      iceServers: [{ urls: "stun:${host}:${port}" }, { urls: "turn:${host}:${port}?transport=udp", username: "${CANARY}", credential: "x" }],
    });
    pc.createDataChannel("x");
    const remote = new RTCPeerConnection();
    remote.createDataChannel("y");
    await pc.setLocalDescription(await pc.createOffer());
    await remote.setRemoteDescription(pc.localDescription);
    await remote.setLocalDescription(await remote.createAnswer());
    await pc.setRemoteDescription(remote.localDescription);
    await pc.addIceCandidate({ candidate: "candidate:1 1 udp 2122260223 ${host} ${port} typ host", sdpMid: "0", sdpMLineIndex: 0 });
  })().catch(() => {});`;

test("WebRTC sends no UDP around the guard, even where the page keeps RTCPeerConnection", async () => {
  // The launch switch alone: a plain context, the constructors left in place.
  const sink = await udpSink();
  try {
    const context = await browser.newContext();
    const page = await context.newPage();
    await page.goto(`${origin}/page`);
    assert.equal(await page.evaluate(() => typeof RTCPeerConnection), "function");
    await page.evaluate(webrtcTowards("127.0.0.1", sink.port));
    await page.waitForTimeout(3000);
    assert.equal(sink.datagrams, 0);
    await context.close();
  } finally {
    await sink.close();
  }
});

test("a guarded context has no WebRTC in any of its frames", async () => {
  const context = await guardContext(await browser.newContext());
  const page = await context.newPage();
  await page.goto(`${origin}/page`);
  await page.setContent('<iframe srcdoc="<p>framed</p>"></iframe>');
  const frame = page.frames()[1];
  assert.equal(await page.evaluate(() => typeof RTCPeerConnection), "undefined");
  assert.equal(await frame.evaluate(() => typeof RTCPeerConnection), "undefined");
  await context.close();
});

test("an address Node cannot parse is refused, and the tour's checks fail closed", async () => {
  const { context, page } = await fresh();
  await page.setContent('<img src="http://xn--a/x.png">');
  await page.waitForTimeout(500);
  await page.goto(`${origin}/page`);
  assert.equal(await page.locator("h1").textContent(), "allowed page");
  await context.close();
  const allowedSet = allowedHosts(undefined);
  assert.equal(isElsewhere("http://xn--a/", allowedSet), true);
  assert.equal(isElsewhere("file:///C:/demo.png", allowedSet), true);
  assert.equal(isElsewhere("chrome-error://chromewebdata/", allowedSet), true);
  assert.equal(isElsewhere("about:blank", allowedSet), false);
  assert.equal(isElsewhere("http://LOCALHOST:3000/admin", allowedSet), false);
});

/** A server on the allowed host that answers every request with the raw bytes `answer`. */
async function rawServer(answer) {
  const server = net.createServer((socket) => {
    socket.on("error", () => {});
    socket.once("data", () => socket.end(answer));
  });
  await listen(server, ALLOWED_ADDRESS);
  return server;
}

test("an allowed server's broken answer is a 502, and the guard keeps serving", async () => {
  const broken = [
    "HTTP/1.1 200 O\x01K\r\nContent-Length: 0\r\n\r\n", // a control character in the reason
    "HTTP/1.1 099 Early\r\nContent-Length: 0\r\n\r\n", // a status below 100
    "HTTP/1.1 101 Switching Protocols\r\nConnection: upgrade\r\nUpgrade: x\r\n\r\n",
  ];
  for (const answer of broken) {
    const server = await rawServer(answer);
    try {
      const { context, page } = await fresh();
      const response = await page.goto(`http://localhost:${server.address().port}/x`, {
        timeout: 10000,
      });
      assert.equal(response.status(), 502, JSON.stringify(answer));
      await context.close();
    } finally {
      server.close();
    }
  }
  const { context, page } = await fresh();
  await page.goto(`${origin}/page`);
  assert.equal(await page.locator("h1").textContent(), "allowed page");
  await context.close();
});

test("a tunnel goes to the port it names: 80 stays 80, and no port is no tunnel", () => {
  assert.deepEqual(tunnelTarget("127.0.0.1:80"), { host: "127.0.0.1", port: 80 });
  assert.deepEqual(tunnelTarget("LOCALHOST:443"), { host: "localhost", port: 443 });
  assert.deepEqual(tunnelTarget("[::1]:8080"), { host: "::1", port: 8080 });
  for (const authority of [
    "localhost",
    "localhost:",
    "localhost:0",
    "localhost:70000",
    ":443",
    "a:b",
  ]) {
    assert.equal(tunnelTarget(authority), null, authority);
  }
});

test("an IPv6 staging host is the same host however it is written", () => {
  for (const staging of ["::1", "[::1]"]) {
    const set = allowedHosts(staging);
    assert.equal(permits(set, "[::1]"), true);
    assert.equal(permits(set, "::1"), true);
    assert.equal(isElsewhere("http://[::1]:8080/", set), false);
  }
});

test("Node's proxy settings never send the guard's traffic to another host", async () => {
  // The guard runs in a child process with Node's env proxy on, aimed at the other host.
  const child = spawn(
    process.execPath,
    [
      "--input-type=module",
      "-e",
      `import { startGuard } from ${JSON.stringify(new URL("./tour-guard.mjs", import.meta.url).href)};
       const guard = await startGuard(new Set(["localhost"]));
       console.log(guard.url);`,
    ],
    {
      env: {
        ...process.env,
        NODE_USE_ENV_PROXY: "1",
        HTTP_PROXY: elsewhere,
        http_proxy: elsewhere,
        NO_PROXY: "",
      },
    },
  );
  try {
    const guardUrl = await new Promise((resolve, reject) => {
      child.stdout.once("data", (chunk) => resolve(String(chunk).trim()));
      child.once("exit", (code) => reject(new Error(`guard exited ${code}`)));
    });
    leaks.connections = 0;
    leaks.requests.length = 0;
    const proxy = new URL(guardUrl);
    const body = await new Promise((resolve, reject) => {
      const request = http.request(
        { host: proxy.hostname, port: proxy.port, path: `${origin}/page`, agent: false },
        (answer) => {
          let text = "";
          answer.on("data", (chunk) => (text += chunk));
          answer.on("end", () => resolve(text));
        },
      );
      request.on("error", reject);
      request.end();
    });
    assert.match(body, /allowed page/);
    assert.equal(leaks.connections, 0);
  } finally {
    child.kill();
  }
});

// ---- Names and addresses (round 2, B2): a resolver never decides where an allowed name goes. ----

const listenAt = (server, host, port) =>
  new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, host, resolve);
  });

const closeServer = (server) => {
  server.closeAllConnections();
  return new Promise((resolve) => server.close(resolve));
};

/** A server that counts its TCP connections and records its requests: a sink. */
function sink(answer = "") {
  const seen = { connections: 0, requests: [] };
  const server = http.createServer(async (request, response) => {
    let body = "";
    for await (const chunk of request) body += chunk;
    seen.requests.push({ path: request.url, canary: body.includes(CANARY) });
    response.writeHead(200, { "content-type": "text/plain" }).end(answer);
  });
  server.on("connection", () => (seen.connections += 1));
  return { server, seen };
}

/** An address of this machine that is not loopback, or another loopback address when it has
 * none: either way, not one `localhost` may go to. */
const strayAddress = () =>
  Object.values(networkInterfaces())
    .flat()
    .find((entry) => entry?.family === "IPv4" && !entry.internal)?.address ?? "127.0.0.2";

/** Makes this process's resolver answer `localhost` with `address` (both of Node's APIs, as a
 * hosts file would), recording each time it is asked. */
function misresolve(address) {
  const asked = [];
  const saved = { lookup: dns.lookup, promised: dns.promises.lookup };
  dns.lookup = function lookup(host, options, callback) {
    if (host !== "localhost") return saved.lookup.apply(this, arguments);
    asked.push(host);
    const done = typeof options === "function" ? options : callback;
    const all = typeof options === "object" && options?.all;
    process.nextTick(() => (all ? done(null, [{ address, family: 4 }]) : done(null, address, 4)));
  };
  dns.promises.lookup = async (host, options) => {
    if (host !== "localhost") return saved.promised(host, options);
    asked.push(host);
    return options?.all ? [{ address, family: 4 }] : { address, family: 4 };
  };
  return {
    asked,
    restore: () => {
      dns.lookup = saved.lookup;
      dns.promises.lookup = saved.promised;
    },
  };
}

/** A request for `url` through `proxy` (a POST of `body` when given): its status and text. */
function throughProxy(proxy, url, body) {
  const { port } = new URL(proxy.url);
  return new Promise((resolve, reject) => {
    const request = http.request(
      {
        host: "127.0.0.1",
        port,
        path: url,
        method: body === undefined ? "GET" : "POST",
        headers: { host: new URL(url).host },
        agent: false,
      },
      (answer) => {
        let text = "";
        answer.on("data", (chunk) => (text += chunk));
        answer.on("end", () => resolve({ status: answer.statusCode, text }));
      },
    );
    request.on("error", reject);
    request.end(body);
  });
}

/** A tunnel to `authority` asked of `proxy`: the status line it answers, or "closed". */
function tunnelThrough(proxy, authority) {
  const { port } = new URL(proxy.url);
  return new Promise((resolve) => {
    let seen = "";
    const socket = net.connect(Number(port), "127.0.0.1", () =>
      socket.write(`CONNECT ${authority} HTTP/1.1\r\nHost: ${authority}\r\n\r\n`),
    );
    socket.on("error", () => {});
    socket.on("data", (chunk) => {
      seen += chunk;
      if (seen.includes("\r\n")) socket.destroy();
    });
    socket.on("close", () => resolve(seen.split("\r\n")[0] || "closed"));
  });
}

test("the allowed server listens on the guards' address, where no guard can get its port number", () => {
  assert.equal(allowed.address().address, ALLOWED_ADDRESS);
  assert.equal(new URL(guard.url).hostname, ALLOWED_ADDRESS);
});

test("a server for localhost on [::1] loses to a guard that holds its port number on 127.0.0.1", async (t) => {
  // The failure of #1002, made on purpose, and the reason for ALLOWED_ADDRESS: a server on the
  // other loopback address, at the guard's own port number. The request for it reaches the
  // guard itself, which refuses the bare path it is then sent.
  const { port } = new URL(guard.url);
  const { server, seen } = sink("reached by the name alone");
  try {
    await listenAt(server, "::1", Number(port));
  } catch (error) {
    t.skip(`this machine does not let a server listen on [::1]:${port} (${error.code})`);
    return;
  }
  try {
    const answer = await throughProxy(guard, `http://localhost:${port}/page`);
    assert.deepEqual(answer, { status: 400, text: "Bad Request (the demo tour's host guard)" });
    assert.equal(seen.connections, 0);
  } finally {
    await closeServer(server);
  }
});

/** Whether nothing listens on `host` at `port`: a server of our own can take the number there.
 * It takes the number and gives it back, and does not connect: a connection to the other host
 * would count as a leak. A machine without the address has nothing listening on it either. */
async function unheld(host, port) {
  const probe = http.createServer();
  try {
    await listenAt(probe, host, port);
  } catch (error) {
    if (error.code === "EADDRINUSE") return false;
    if (error.code === "EADDRNOTAVAIL" || error.code === "EAFNOSUPPORT") return true;
    throw error;
  }
  await closeServer(probe);
  return true;
}

/** Whether nothing listens at `port` on loopback: the two addresses a guard tries for
 * `localhost`. */
const unheldOnLoopback = async (port) =>
  (await unheld("127.0.0.1", port)) && (await unheld("::1", port));

// How many numbers the system may pick for one server. A second pick is already rare (the
// four servers this file keeps on loopback hold 4 numbers of about 7,000), so five in a row
// means something else is wrong, and the test says so.
const PICKS = 5;

/** Puts `server` on `address` at a port number that nothing on loopback holds, and returns the
 * number. The system gives each number once per address, so the one it picks on `address` can
 * be one a server of this file holds on 127.0.0.1 (#1004). Then `server` is closed and the
 * system picks again. `first` is for the test that makes that happen: the number to try
 * before the system picks. */
async function listenClearOfLoopback(server, address, first = 0) {
  for (let pick = 1; pick <= PICKS; pick += 1) {
    await listenAt(server, address, pick === 1 ? first : 0);
    const { port } = server.address();
    if (await unheldOnLoopback(port)) return port;
    await closeServer(server);
  }
  throw new Error(`${PICKS} port numbers picked on ${address}, none of them free on loopback`);
}

test("a port number held on loopback is seen: there a guard finds a server when asked for localhost", async (t) => {
  // What the next test must not meet (#1004), made on purpose: the port number it asks
  // `localhost` for is held by a server on loopback. A guard goes to loopback for that name,
  // so the server answers where the test expects no answer at all.
  const held = sink("held on loopback");
  await listen(held.server, "127.0.0.1");
  const { port } = held.server.address();
  try {
    const answer = await throughProxy(guard, `http://localhost:${port}/page`);
    assert.deepEqual(answer, { status: 200, text: "held on loopback" });
    assert.equal(await unheldOnLoopback(port), false);
  } finally {
    await closeServer(held.server);
  }

  // The control: a number no server holds. And the other loopback address counts too, since
  // a guard tries it second.
  const spare = sink();
  await listen(spare.server, "127.0.0.1");
  const free = spare.server.address().port;
  await closeServer(spare.server);
  assert.equal(await unheldOnLoopback(free), true);
  try {
    await listenAt(spare.server, "::1", free);
  } catch (error) {
    t.diagnostic(
      `[::1]:${free} not tried: this machine does not let a server listen there (${error.code})`,
    );
    return;
  }
  try {
    assert.equal(await unheldOnLoopback(free), false);
  } finally {
    await closeServer(spare.server);
  }
});

test("a server given a port number that is held on loopback is put on another", async () => {
  // The collision of #1004, made on purpose: the first number the stray server gets is one a
  // server on loopback holds. It must end on another, which nothing on loopback holds.
  const address = strayAddress();
  const held = sink("held on loopback");
  await listen(held.server, "127.0.0.1");
  const taken = held.server.address().port;
  const { server } = sink("the stray address");
  const listened = [];
  server.on("listening", () => listened.push(server.address().port));
  try {
    const port = await listenClearOfLoopback(server, address, taken);
    assert.equal(listened[0], taken); // the collision did happen
    assert.ok(listened.length > 1);
    assert.equal(listened.at(-1), port);
    assert.notEqual(port, taken);
    assert.deepEqual(
      { address: server.address().address, port: server.address().port },
      { address, port },
    );
    assert.equal(await unheldOnLoopback(port), true);
  } finally {
    await closeServer(server);
    await closeServer(held.server);
  }
});

test("a resolver that sends localhost elsewhere is never asked: a form, a request and a tunnel stay on loopback", async () => {
  const address = strayAddress();
  const { server, seen } = sink("the stray address");
  const wrong = misresolve(address);
  const lied = await startGuard(new Set(["localhost"]));
  const behind = await launchGuarded(chromium, lied, { channel: CHANNEL, headless: true });
  try {
    // The stray server's port number is picked last, once this test's guard and browser are
    // there: nothing is started after it, so "nothing listens on that port on loopback",
    // which the end of this test relies on, is checked and stays true (#1004).
    const port = await listenClearOfLoopback(server, address);
    // The control: the resolver does lie, and Node's own connections follow it.
    const control = await new Promise((resolve, reject) => {
      http
        .get(`http://localhost:${port}/control`, (answer) => resolve(answer.statusCode))
        .on("error", reject);
    });
    assert.equal(control, 200);
    assert.equal(seen.connections, 1);
    seen.connections = 0;
    seen.requests.length = 0;
    wrong.asked.length = 0;

    const page = await behind.newPage();
    await page.goto(`${origin}/page`);
    await page.setContent(form(`http://localhost:${port}/dns-browser`));
    await Promise.all([
      page.waitForURL(`http://localhost:${port}/dns-browser`),
      page.locator("button").click(),
    ]);
    const posted = await throughProxy(lied, `http://localhost:${port}/dns-http`, CANARY);
    const tunnel = await tunnelThrough(lied, `localhost:${port}`);

    // Each went to loopback, where nothing listens on that port: no answer, never the sink.
    assert.equal(posted.status, 502);
    assert.notEqual(tunnel, "HTTP/1.1 200 Connection Established");
    assert.equal(seen.connections, 0);
    assert.deepEqual(seen.requests, []);
    assert.deepEqual(wrong.asked, []);
  } finally {
    wrong.restore();
    await behind.close();
    await lied.close();
    await closeServer(server);
  }
});

test("the staging host is resolved once: an answer that changes later is never asked for", async () => {
  // Two servers on one port: the address the staging host first resolves to, and the one a
  // rebinding resolver gives every time after.
  const first = sink("staging");
  await listen(first.server, "127.0.0.1");
  const port = first.server.address().port;
  const later = sink("rebound");
  await listenAt(later.server, "127.0.0.2", port);
  const answers = [];
  const resolve = async (host) => {
    answers.push(host);
    return [{ address: answers.length === 1 ? "127.0.0.1" : "127.0.0.2", family: 4 }];
  };
  const staged = await startGuard(new Set(["localhost", "staging.test"]), {
    allowPrivate: true,
    resolve,
  });
  const behind = await launchGuarded(chromium, staged, { channel: CHANNEL, headless: true });
  try {
    for (let n = 0; n < 3; n += 1) {
      const answer = await throughProxy(staged, `http://staging.test:${port}/again`, CANARY);
      assert.deepEqual(answer, { status: 200, text: "staging" });
    }
    assert.equal(
      await tunnelThrough(staged, `staging.test:${port}`),
      "HTTP/1.1 200 Connection Established",
    );
    const page = await behind.newPage();
    for (let n = 0; n < 2; n += 1) {
      await page.goto(`http://staging.test:${port}/browser`);
      assert.equal(await page.locator("body").textContent(), "staging");
    }

    assert.deepEqual(answers, ["staging.test"]);
    assert.equal(later.seen.connections, 0);
    assert.ok(first.seen.requests.length >= 5, JSON.stringify(first.seen.requests));
  } finally {
    await behind.close();
    await staged.close();
    await closeServer(first.server);
    await closeServer(later.server);
  }
});

/** What starting a guard came to: its error's message, or "started" (and the guard closed at
 * once, so one that should have been refused never keeps the test run open). */
const refusal = (started) =>
  started.then(
    async (guard) => {
      await guard.close();
      return "started";
    },
    (error) => error.message,
  );

test("the staging host never points at link-local, metadata or non-unicast addresses, nor at private ones unless allowed", async () => {
  // [what the resolver answers, DEMO_STAGING_ALLOW_PRIVATE, whether the guard starts]
  const cases = [
    [["203.0.113.10"], false, true],
    [["2001:db8::10"], false, true],
    [["10.0.0.5"], false, false],
    [["10.0.0.5"], true, true],
    [["172.16.0.1"], false, false],
    [["192.168.1.2"], false, false],
    [["100.64.0.1"], false, false],
    [["127.0.0.1"], false, false],
    [["127.0.0.1"], true, true],
    [["::1"], false, false],
    [["fc00::1"], false, false],
    [["fc00::1"], true, true],
    [["::ffff:10.0.0.5"], false, false],
    [["169.254.169.254"], true, false],
    [["::ffff:169.254.169.254"], true, false],
    [["fd00:ec2::254"], true, false],
    [["100.100.100.200"], true, false],
    [["fe80::1"], true, false],
    [["fe80::1%1"], true, false],
    [["2001:db8::10%1"], true, false],
    [["0.0.0.0"], true, false],
    [["::"], true, false],
    [["224.0.0.1"], true, false],
    [["255.255.255.255"], true, false],
    [["64:ff9b::a9fe:a9fe"], true, false],
    // Every address it has, not the first one only.
    [["203.0.113.10", "10.0.0.5"], false, false],
    [["203.0.113.10", "169.254.169.254"], true, false],
    [[], true, false],
  ];
  for (const [addresses, allowPrivate, starts] of cases) {
    const resolve = async () =>
      addresses.map((address) => ({ address, family: net.isIP(address) }));
    const started = startGuard(new Set(["localhost", "staging.test"]), { allowPrivate, resolve });
    const label = `${JSON.stringify(addresses)} allowPrivate=${allowPrivate}`;
    if (starts) {
      assert.equal(await refusal(started), "started", label);
    } else {
      assert.match(await refusal(started), /host guard/, label);
    }
  }
});

test("loopback hosts and an address as written are never resolved; a resolver failure stops the guard", async () => {
  const asked = [];
  const resolve = async (host) => {
    asked.push(host);
    throw new Error(`getaddrinfo ENOTFOUND ${host}`);
  };
  const local = startGuard(new Set(["localhost", "127.0.0.1", "::1", "203.0.113.10"]), {
    resolve,
  });
  assert.equal(await refusal(local), "started");
  assert.match(await refusal(startGuard(new Set(["10.0.0.5"]), { resolve })), /10\.0\.0\.5/);
  assert.deepEqual(asked, []);
  assert.match(
    await refusal(startGuard(new Set(["staging.test"]), { resolve })),
    /ENOTFOUND staging\.test/,
  );
  assert.deepEqual(asked, ["staging.test"]);
});
