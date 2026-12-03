# Network Security & Egress Isolation

## Defense-in-Depth Architecture

1. **IDNA & Port-Aware Allowlists (`HostRule`):**
   - Exact hosts (`example.com`), explicit ports (`api.example.com:8443`), and strict dot-bounded wildcards (`*.example.com`, matching `sub.example.com` but **not** bare apex `example.com` or `evil-example.com`).
2. **Scheme & Credential Restrictions:**
   - Permits `http`/`https` (and `ws`/`wss` for inspected WebSocket traffic); blocks `file://`, `javascript:`, `ftp:`, and URLs embedding `user:pass@`.
3. **SSRF & IP Obfuscation Blocking:**
   - Rejects RFC1918 private IPs, `127.0.0.0/8` / `::1` loopback, `169.254.0.0/16` link-local / cloud metadata (`169.254.169.254`), decimal/octal/hex obfuscated IPv4, and IPv4-mapped IPv6 (`::ffff:127.0.0.1`) unless `allow_private_networks=True`.
   - Optional pre-request DNS validation (`check_dns=True`) rejects domains resolving to blocked IPs (`DNS_RESOLUTION_FAILED` when fail-closed).
4. **Zero-Race Browser + Page CDP `Fetch` Interception:**
   - `Target.setAutoAttach(..., waitForDebuggerOnStart=True, flatten=True)` pauses child popups/iframes at creation before JS execution.
   - Browser-level `Fetch.enable` and page-level `NetworkMonitor` intercept top-level navigations, 3xx redirects, subframes, scripts, XHR/Fetch, WebSockets, and popups before outbound TCP requests leave Chromium.

## Limitations of In-Browser CDP Enforcement

> [!WARNING]
> Chrome DevTools Protocol (`Fetch.enable`) operates inside Chromium's application/network service layer. WebRTC UDP ICE probes, OS DNS prefetches outside Fetch, QUIC/internal browser updates, or compromised renderer edge cases may still attempt OS-level egress if no external network boundary is present.

## External Egress Proxy Isolation (`EgressAllowlistProxy`)

For untrusted or high-assurance workloads, pair Chromium with `darkwing-duck proxy` so Chromium has no direct route outside the loopback proxy:

```bash
darkwing-duck proxy --allowed-host example.com --port 8899 --audit-path logs/proxy.jsonl
```

Launch Chromium with `--proxy-server=http://127.0.0.1:8899` and `--proxy-bypass-list=<-loopback>` (so CDP WebSocket IPC remains direct on loopback):

- `EgressAllowlistProxy` validates HTTP requests and HTTPS `CONNECT` tunnels against the exact same `Policy` host/scheme rules and DNS-resolution IP checks before dialing upstream sockets, returning `403 Forbidden` on policy violations.
