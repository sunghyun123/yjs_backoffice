# yj-thinkwise — 씽크와이즈 맵 조회 MCP 중계 (Claude Desktop 확장)

대표이사 PC의 Claude Desktop에서 씽크와이즈에 들어가지 않고 맵 내용을 묻기 위한 중계. 설계는 `씽크와이즈MCP_설계.md`.

```
Claude Desktop → yj-thinkwise(이 확장) → Tailscale → 대시보드 서버 /api/webmap/* → 맵 사본(10분마다 갱신)
```

| 도구 | 하는 일 |
|---|---|
| `search_maps` | 모든 맵에서 낱말로 가지를 찾는다 |
| `read_map` | 맵이나 가지 하나의 아래 내용을 읽는다 |
| `recent_changes` | 최근 며칠 동안 바뀐 가지를 본다 |
| `list_maps` | 볼 수 있는 맵 목록 |

- **읽기 전용.** 맵을 고치지 못한다. 비밀번호도 갖지 않는다.
- 신원 단위는 사람이 아니라 'PC의 Tailscale 로그인'이다. 그 PC에서 도는 프로그램은 누구든 이 API를 부를 수 있다.
- 읽은 맵 내용은 Claude(Anthropic)로 전송된다.
- 메일 확장(`mcp/`)과 따로 둔다. 한쪽을 바꿔도 다른 쪽을 다시 설치하지 않는다.

## 개발과 패키징

```powershell
npm ci
npm test
npm run pack    # dist/yj-thinkwise.mcpb (git에 올리지 않음)
```

- 코드를 바꾸면 `manifest.json`·`package.json`·`server/index.js`의 버전을 올린 뒤 패키징한다. 버전이 같으면 설치된 확장이 새것으로 인식되지 않는다.
- `.mcpbignore`의 패턴은 반드시 `/`로 시작한다(이유는 `mcp/README.md`).

## 대표이사 PC 설치

1. 그 PC의 Tailscale 계정이 서버 `.env`의 `APP_ALLOWED_TAILSCALE_USERS`와 `WEBMAP_ALLOWED_TAILSCALE_USERS` **둘 다**에 있는지 확인
2. `yj-thinkwise.mcpb`를 더블클릭하고 서버 주소 확인
3. 새 대화에서 "씽크와이즈에서 오늘 바뀐 내용 알려줘"로 확인

## 응답에서 볼 것

| 표시 | 뜻과 볼 곳 |
|---|---|
| 기준 시각 | 이 시각까지의 맵 내용이다 |
| 자료 전송이 멈춰 있습니다 | 웹버전 서버의 `~/yjs_webmap/cron.err`, 대시보드 서버 `data/webmap/webmap.db`의 `sync_state` |
| 아직 서버에 도착하지 않았습니다 | 첫 전송이 끝나지 않음. 위와 같은 곳 |
| 빠짐 / 하위 N개 더 | 양이 많아 일부만 실음. Claude가 이어서 읽을 수 있다 |
| 대시보드 서버에 연결하지 못했습니다 | 이 PC의 Tailscale이 꺼졌거나 서버가 꺼짐 |
| 403 | 1번의 허용 목록에 없음 |
| 아직 배포되지 않았습니다(404) | 서버 코드가 옛 버전 |
