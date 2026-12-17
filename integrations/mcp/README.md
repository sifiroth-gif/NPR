# NPR — portable MCP tool handlers

Source-only integration prepared for a private ChatGPT Sites plugin. No endpoint, plugin, new account, external server or phone installation is created here. No changes to the literary engine, workflow on npr/chat, game history or active request. The runtime-neutral JavaScript implementation mirrors the existing Python execution client for HTTP-based hosting; tests run under Node in GitHub CI only.

The authenticated host must bind these functions to its native MCP tool definitions and authorize the actual user for this repository. Do not expose unauthenticated write tools or send tokens to the browser. The GitHub credential must permit contents writes and trigger Actions; prefer the existing authorized GitHub connection if the runtime exposes an appropriate server-side request function. Never request tokens in the game chat. Use server-side secrets only if necessary and supported. No additional storage required.

| Tool | Input | Result |
| --- | --- | --- |
| npr_context | none | pinned NEXT/TURN, basis and fold lag |
| npr_execute | exact npr-chat/2 request envelope | terminal response or pending with original nonce |
| npr_wait | existing nonce | terminal response or pending, never submits |

The adapter does not generate arbitration or prose. Preserve the existing request format in docs/SCENE_PIPELINE.md. Return saved gm without changes. Draft prose is withheld until confirmed; the recoverable marker allows existing resume op. No extra inference. Wait timeout is not a failed turn. On conflict or pending check the same nonce and TURN, not a new game action. No promise of end-to-end single-response delivery until the host timeout and authentication are tested.

Tests use fake GitHub responses, a controlled clock, real UTF-8/base64 conversion and fixed GitHub origin; no live game calls. Run: node --test integrations/mcp/npr-tools.test.mjs. Only after hosting is available: deploy privately in ChatGPT Sites, bind the three handlers and exercise a read-only context call, then an isolated transport test before enabling live writes. Keep the current GitHub connector fallback. Do not deploy this code to a separate host merely because Sites is unavailable.

Catalog reference: https://github.com/punkpeye/awesome-mcp-servers . Sites hosting documentation: https://help.openai.com/en/articles/20001547-hosting-a-plugin-with-chatgpt-sites .
