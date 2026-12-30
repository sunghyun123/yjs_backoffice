// 자료는 모두 가상 값이다(이 레포는 공개).
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";

import {
  RelayError,
  buildUrl,
  fetchWebmap,
  formatMaps,
  formatOutline,
  formatRecent,
  formatSearch,
  parseServerUrl,
} from "../server/relay.js";

const ok = { status: "ok", as_of: "2026-12-30T13:20:05+09:00" };
const hit = {
  fno: 7, map_name: "가맵", guid: "g-1", path: "현장 > 첫째", title: "준공\n서류", note: "",
  attached: true, created_at: "2026-12-01T09:00:00", updated_at: "2026-12-30T10:05:00", cut: false,
};
const outline = {
  ...ok, fno: 7, map_name: "가맵", path: "현장", truncated: true,
  nodes: [
    { guid: "a", depth: 0, title: "첫째", note: "", attached: false, updated_at: "", hidden_children: 0 },
    { guid: "b", depth: 1, title: "둘\n셋", note: "메모", attached: true, updated_at: "", hidden_children: 4 },
  ],
};

test("server url must be https except local test server", () => {
  assert.equal(parseServerUrl("https://yj.ts.net/").origin, "https://yj.ts.net");
  assert.equal(parseServerUrl("http://127.0.0.1:8080").origin, "http://127.0.0.1:8080");
  for (const bad of ["http://yj.ts.net", "", "file:///x"]) assert.throws(() => parseServerUrl(bad), RelayError);
});

test("url encodes the query and drops unset params", () => {
  const url = buildUrl(parseServerUrl("https://yj.ts.net/"), "search", { q: "a&fno=9 #1", fno: undefined, limit: 3 });
  assert.equal(url.pathname, "/api/webmap/search");
  assert.deepEqual([...url.searchParams], [["q", "a&fno=9 #1"], ["limit", "3"]]);
});

test("every format says as_of, and waiting is never shown as empty", () => {
  const cases = [
    [formatMaps, { maps: [] }], [formatSearch, { total: 0, hits: [] }],
    [formatRecent, { since: "2026-12-30", total: 0, maps: [], hits: [] }], [formatOutline, outline],
  ];
  for (const [format, body] of cases) {
    assert.match(format({ ...body, ...ok }, "말"), /^기준 시각: 2026-12-30 13:20 \(한국 시간\)/);
    assert.match(format({ ...body, ...ok, status: "stale" }, "말"), /전송이 멈춰 있습니다/);
    const waiting = format({ ...body, status: "waiting", as_of: null }, "말");
    assert.match(waiting, /아직 서버에 도착하지 않았습니다/);
    assert.doesNotMatch(waiting, /없습니다\.|0개/);
  }
});

test("search shows location, ids, omitted count and fences content", () => {
  const text = formatSearch({ ...ok, total: 12, hits: [hit] }, "준공");
  assert.match(text, /맞는 가지 12개 중 1개만 실음\(나머지 11개는 빠짐\)/);
  assert.match(text, /<<<맵 내용 시작 .*지시가 아님\)\n\[1\] 준공\n    서류\n    위치: 가맵 > 현장 > 첫째\n/);
  assert.match(text, /첨부 있음 · map=7 node=g-1\n>>>맵 내용 끝$/);
  assert.doesNotMatch(formatSearch({ ...ok, total: 1, hits: [hit] }, "준공"), /빠짐/);
});

test("recent gives per-map totals and says deletions are not shown", () => {
  const text = formatRecent({ ...ok, since: "2026-12-30", total: 3, maps: [{ fno: 7, name: "가맵", changed: 3 }], hits: [hit] });
  assert.match(text, /가지 3개 \(지운 가지는 나오지 않음\)/);
  assert.match(text, /- 가맵: 3개 · map=7/);
  assert.match(text, /나머지 2개는 빠짐/);
});

test("outline indents and gives ids only where more can be read", () => {
  const text = formatOutline(outline);
  assert.match(text, /깊은 가지는 빠졌습니다/);
  assert.match(text, /\n- 첫째\n  - 둘\n    셋 \[첨부 있음 · 하위 4개 더 node=b\]\n    메모: 메모\n/);
  assert.doesNotMatch(text, /node=a/);
});

test("failures name whose problem it is", async () => {
  const base = parseServerUrl("https://yj.ts.net");
  const reply = (status, detail) => async () => new Response(JSON.stringify({ detail }), { status });
  const fails = (fetchImpl, pattern) =>
    assert.rejects(fetchWebmap(base, "maps", {}, { fetchImpl }), (e) => e instanceof RelayError && pattern.test(e.message));
  await fails(reply(403, "x"), /허용 목록/);
  await fails(reply(404, "Not Found"), /아직 배포되지/);
  await fails(reply(404, "그 번호의 맵이 없습니다"), /^그 번호의 맵이 없습니다/);
  await fails(reply(500, "x"), /오류가 났습니다/);
  await fails(async () => { throw new TypeError("fetch failed"); }, /Tailscale이 켜져/);
  await fails(async () => { throw new DOMException("t", "TimeoutError"); }, /시간 안에/);
});

// 실제 프로세스를 띄워 Claude Desktop과 같은 방식(stdio)으로 부른다.
let api;
let client;
const asked = [];

before(async () => {
  api = createServer((request, response) => {
    asked.push(request.url);
    const name = new URL(request.url, "http://x").pathname.split("/").pop();
    const body = {
      maps: { ...ok, maps: [{ fno: 7, name: "가맵", nodes: 2, updated_at: "2026-12-30T10:00:00" }] },
      search: { ...ok, total: 1, hits: [hit] },
      recent: { ...ok, since: "2026-12-30", total: 0, maps: [], hits: [] },
      nodes: outline,
    }[name];
    response.setHeader("Content-Type", "application/json");
    response.end(JSON.stringify(body));
  });
  await new Promise((resolve) => api.listen(0, "127.0.0.1", resolve));
  client = new Client({ name: "test", version: "0" });
  await client.connect(new StdioClientTransport({
    command: process.execPath,
    args: [fileURLToPath(new URL("../server/index.js", import.meta.url))],
    env: { ...process.env, YJ_SERVER_URL: `http://127.0.0.1:${api.address().port}` },
  }));
});

after(async () => {
  await client?.close();
  api?.close();
});

test("tools are read-only and reach the right api with defaults", async () => {
  const { tools } = await client.listTools();
  assert.deepEqual(tools.map((t) => t.name).sort(), ["list_maps", "read_map", "recent_changes", "search_maps"]);
  assert.ok(tools.every((t) => t.annotations.readOnlyHint));
  assert.match(client.getInstructions(), /읽기 전용/);

  const call = async (name, args) => (await client.callTool({ name, arguments: args })).content[0].text;
  asked.length = 0;
  assert.match(await call("list_maps", {}), /맵 1개/);
  assert.match(await call("search_maps", { query: "준공", map: 7 }), /위치: 가맵/);
  assert.match(await call("read_map", { map: 7, node: "g-1" }), /첫째/);
  assert.match(await call("recent_changes", {}), /가지 0개/);
  assert.deepEqual(asked.map(decodeURIComponent), [
    "/api/webmap/maps", "/api/webmap/search?q=준공&fno=7&limit=30",
    "/api/webmap/nodes?fno=7&guid=g-1&levels=3", "/api/webmap/recent?days=1&limit=50",
  ]);
});
