import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { z } from "zod";

import {
  INSTRUCTIONS,
  RelayError,
  fetchWebmap,
  formatMaps,
  formatOutline,
  formatRecent,
  formatSearch,
  parseServerUrl,
} from "./relay.js";

const server = new McpServer({ name: "yj-thinkwise", version: "0.1.0" }, { instructions: INSTRUCTIONS });

const mapNo = z.number().int().min(1).describe("맵 번호. 다른 도구의 답에 map=번호로 나온다");

function register(name, title, description, inputSchema, run) {
  server.registerTool(
    name,
    { title, description, inputSchema, annotations: { readOnlyHint: true, openWorldHint: false } },
    async (args) => {
      try {
        // 설정은 호출마다 읽는다. 주소를 잘못 넣어도 기동은 되고, 실패 이유가 대화에 그대로 보이게.
        const text = await run(parseServerUrl(process.env.YJ_SERVER_URL), args);
        return { content: [{ type: "text", text }] };
      } catch (error) {
        const text = error instanceof RelayError ? error.message : "맵을 가져오지 못했습니다.";
        // stdout은 MCP 통신 전용이라 진단은 stderr로만 남긴다(찾은 말과 맵 내용은 남기지 않는다).
        console.error(`[yj-thinkwise] ${name} 실패: ${error?.name ?? "Error"}`);
        return { isError: true, content: [{ type: "text", text }] };
      }
    },
  );
}

register(
  "search_maps",
  "씽크와이즈에서 찾기",
  "회사 씽크와이즈의 모든 맵에서 낱말이 모두 맞는 가지를 찾는다. 씽크와이즈·맵에 적힌 현장, 공사, 사람, 일정, 진행 상황을 물으면 먼저 쓴다. 문장이 아니라 핵심 낱말 1~3개를 띄어서 넣는다(예: '○○현장 준공'). 한 낱말은 상위 가지나 맵 이름에 있어도 된다. 안 나오면 낱말을 줄이거나 바꿔 다시 찾는다.",
  {
    query: z.string().trim().min(1).max(100).describe("띄어쓰기로 나눈 낱말. 모두 맞아야 나온다"),
    map: mapNo.optional().describe("맵 하나에서만 찾을 때 그 맵 번호"),
    limit: z.number().int().min(1).max(100).default(30).describe("실을 가지 수"),
  },
  async (base, { query, map, limit }) =>
    formatSearch(await fetchWebmap(base, "search", { q: query, fno: map, limit }), query),
);

register(
  "read_map",
  "맵 읽기",
  "맵 하나, 또는 그 안의 가지 하나의 아래 내용을 들여쓰기로 읽는다. 맵 전체는 매우 크니 search_maps에서 찾은 node부터 읽는 것이 좋다. '하위 N개 더'가 붙은 가지는 그 node로 다시 읽는다.",
  {
    map: mapNo,
    node: z.string().min(1).max(100).optional().describe("시작할 가지. 다른 도구의 답에 node=값으로 나온다. 없으면 맵 맨 위부터"),
    levels: z.number().int().min(1).max(20).default(3).describe("몇 단계 아래까지"),
  },
  async (base, { map, node, levels }) =>
    formatOutline(await fetchWebmap(base, "nodes", { fno: map, guid: node, levels })),
);

register(
  "recent_changes",
  "최근에 바뀐 가지",
  "최근 며칠 동안 만들거나 고친 가지를 최근 것부터 본다. '오늘 무엇이 바뀌었나' 같은 질문에 쓴다. 누가 바꿨는지와 지운 가지는 알 수 없다.",
  {
    days: z.number().int().min(1).max(31).default(1).describe("1=오늘, 2=어제부터, 7=최근 일주일"),
    map: mapNo.optional().describe("맵 하나만 볼 때 그 맵 번호"),
    limit: z.number().int().min(1).max(100).default(50).describe("실을 가지 수"),
  },
  async (base, { days, map, limit }) =>
    formatRecent(await fetchWebmap(base, "recent", { days, fno: map, limit })),
);

register(
  "list_maps",
  "맵 목록",
  "볼 수 있는 씽크와이즈 맵의 이름, 가지 수, 마지막 수정 시각을 본다. 어떤 맵이 있는지 묻거나, 사람·부서 이름으로 맵 번호를 찾을 때 쓴다.",
  {},
  async (base) => formatMaps(await fetchWebmap(base, "maps", {})),
);

await server.connect(new StdioServerTransport());
