"use strict";

const http = require("node:http");
const net = require("node:net");

const listenAddress = "127.0.0.1";
const upstreamHost = "iqs-mcp.aliyuncs.com";
const upstreamPort = 443;
const requestedPort = process.argv[2] ?? "18647";
const listenPort = Number(requestedPort);

if (!/^\d{1,5}$/.test(requestedPort) || listenPort < 1 || listenPort > 65535) {
  console.error("CleverSee MCP relay requires a port from 1 to 65535.");
  process.exit(1);
}

const relay = http.createServer(
  {
    headersTimeout: 5000,
    requestTimeout: 5000,
    maxHeaderSize: 4096,
  },
  (_request, response) => {
    response.writeHead(405, { Allow: "CONNECT", Connection: "close" });
    response.end();
  },
);

relay.maxConnections = 16;
relay.setTimeout(5000, (socket) => socket.destroy());

relay.on("connect", (request, client, head) => {
  client.once("error", () => client.destroy());
  if (request.url !== `${upstreamHost}:${upstreamPort}`) {
    client.end("HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n", () =>
      client.destroy(),
    );
    return;
  }

  // HTTP CONNECT leaves the client's TLS session intact. The only outbound
  // socket always uses the fixed vendor endpoint, independent of request data.
  let connected = false;
  const upstream = net.createConnection({
    host: upstreamHost,
    port: upstreamPort,
    family: 4,
  });

  const lifetime = setTimeout(() => client.destroy(), 120_000).unref();
  client.setTimeout(30_000, () => client.destroy());
  client.once("close", () => {
    clearTimeout(lifetime);
    upstream.destroy();
  });

  upstream.setTimeout(8000, () =>
    upstream.destroy(new Error("Upstream timeout")),
  );
  upstream.once("error", () => {
    if (connected) {
      client.destroy();
    } else {
      client.end("HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n");
    }
  });

  upstream.once("connect", () => {
    connected = true;
    upstream.setTimeout(30_000);
    client.write("HTTP/1.1 200 Connection Established\r\n\r\n");
    if (head.length > 0) {
      upstream.write(head);
    }
    upstream.pipe(client);
    client.pipe(upstream);
  });
});

relay.once("error", (error) => {
  console.error(
    `CleverSee MCP relay could not start (${error.code ?? "unknown"}).`,
  );
  process.exitCode = 1;
});

relay.listen(listenPort, listenAddress, () => {
  console.log(
    `CleverSee MCP relay listening on ${listenAddress}:${listenPort}`,
  );
});
