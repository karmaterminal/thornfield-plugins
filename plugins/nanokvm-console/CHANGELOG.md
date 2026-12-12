# Changelog

## 0.1.0 (2026-12-11)

- Added a stdio MCP bridge to NanoKVM-Go's `/api/mcp` for one or many boxes. It forwards screenshot,
  mouse and keyboard tools by default and the media tools only when a box's entry names them.
- Each connection is pinned to the box's certificate public key (SPKI SHA-256) before any HTTP byte is
  written. The API key is read at each request from a private regular file and must have the shape the
  box generates. Redirects are refused, and every HTTP request has a fixed deadline.
- Only HTTP 404 counts as a lost session: the request is sent once more on a new session. A JSON-RPC
  error is reported and never resent, and a reply that ends without its answer is an error. The bridge
  deletes its sessions when its client closes.
- Added the operating skill, the SSH pin procedure and tests against mock boxes that answer as
  NanoKVM-Go does.
