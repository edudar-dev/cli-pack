const HTML = `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>cli-pack — Release packaging &amp; publishing CLI for standalone binaries</title>
  <meta name="description" content="Single packaging.toml manifest for GitHub Releases, npm, PyPI, Homebrew, and standalone installers. Zero third-party Python runtime dependencies.">
  <style>
    :root {
      --bg: #0b0e14;
      --surface: #121722;
      --surface-2: #171e2c;
      --border: #242d3d;
      --text: #e6edf3;
      --muted: #8b949e;
      --accent: #58a6ff;
      --accent-soft: rgba(88, 166, 255, 0.12);
      --green: #3fb950;
      --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: radial-gradient(1200px 600px at 50% -10%, rgba(88, 166, 255, 0.12), transparent), var(--bg);
      color: var(--text);
      font-family: var(--sans);
      line-height: 1.6;
      -webkit-font-smoothing: antialiased;
    }
    .wrap { max-width: 900px; margin: 0 auto; padding: 3.5rem 1.25rem 4rem; }
    .badge {
      display: inline-flex; align-items: center; gap: 0.45rem;
      padding: 0.25rem 0.7rem; border-radius: 999px;
      background: var(--accent-soft); border: 1px solid rgba(88, 166, 255, 0.28);
      color: var(--accent); font-size: 0.8rem; font-weight: 600; letter-spacing: 0.02em;
    }
    h1 { font-size: clamp(2.1rem, 4.5vw, 3rem); line-height: 1.15; margin: 0.9rem 0 0.75rem; letter-spacing: -0.02em; }
    .lead { color: var(--muted); font-size: 1.1rem; max-width: 68ch; margin: 0 0 1.75rem; }
    .actions { display: flex; flex-wrap: wrap; gap: 0.75rem; margin-bottom: 2.5rem; }
    .btn {
      display: inline-flex; align-items: center; gap: 0.45rem;
      padding: 0.6rem 1.05rem; border-radius: 8px; font-weight: 600; font-size: 0.92rem;
      text-decoration: none; border: 1px solid var(--border); background: var(--surface); color: var(--text);
    }
    .btn.primary { background: var(--accent); color: #08111e; border-color: var(--accent); }
    .btn:hover { filter: brightness(1.08); }
    .card {
      background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
      padding: 1.25rem 1.35rem; margin-bottom: 1.25rem;
    }
    h2 { font-size: 1.05rem; margin: 0 0 0.75rem; color: var(--text); }
    pre {
      margin: 0; padding: 0.85rem 1rem; border-radius: 8px; overflow-x: auto;
      background: var(--surface-2); border: 1px solid var(--border);
      font-family: var(--mono); font-size: 0.86rem; color: #dbe7f3;
    }
    pre + pre { margin-top: 0.65rem; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 1rem; margin-bottom: 1.25rem; }
    .feat { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 1.1rem 1.2rem; }
    .feat h3 { margin: 0 0 0.35rem; font-size: 0.96rem; color: var(--text); }
    .feat p { margin: 0; font-size: 0.88rem; color: var(--muted); }
    .targets { display: flex; flex-wrap: wrap; gap: 0.5rem; }
    .pill {
      font-family: var(--mono); font-size: 0.8rem; padding: 0.25rem 0.6rem;
      border-radius: 6px; background: var(--surface-2); border: 1px solid var(--border); color: var(--text);
    }
    .pill.opt { color: var(--muted); }
    footer { margin-top: 2.5rem; color: var(--muted); font-size: 0.85rem; display: flex; flex-wrap: wrap; justify-content: space-between; gap: 0.75rem; }
    footer a { color: var(--accent); text-decoration: none; }
  </style>
</head>
<body>
  <main class="wrap">
    <span class="badge">Python &ge; 3.11 &middot; Zero Runtime Dependencies</span>
    <h1>cli-pack</h1>
    <p class="lead">Shared release packaging and publishing CLI for standalone binaries. Define one <code>packaging.toml</code> manifest to inspect binaries, generate checksums &amp; installers, and publish to npm, PyPI, and Homebrew from GitHub Releases.</p>
    <div class="actions">
      <a class="btn primary" href="https://github.com/edudar-dev/cli-pack">GitHub Repository</a>
      <a class="btn" href="https://github.com/edudar-dev/cli-pack/releases">Releases</a>
    </div>
    <section class="card">
      <h2>Install</h2>
      <pre><code>pip install "cli-pack @ git+https://github.com/edudar-dev/cli-pack.git"</code></pre>
      <pre><code># Or use directly in GitHub Actions (no pre-install required):
uses: edudar-dev/cli-pack/actions/prepare-release@v1</code></pre>
    </section>
    <div class="grid">
      <div class="feat">
        <h3>Single Manifest</h3>
        <p>Configure package metadata, targets, sidecar binaries, platform guardrails, and channels in <code>packaging.toml</code>.</p>
      </div>
      <div class="feat">
        <h3>Binary Header Inspection</h3>
        <p>Pure-Python Mach-O, ELF, and PE inspection infers OS, arch, ABI, and min OS/glibc versions directly from built binaries.</p>
      </div>
      <div class="feat">
        <h3>Multi-Channel Publishing</h3>
        <p>Publishes npm wrapper + platform packages, PEP 427 PyPI wheels, Homebrew formulas, and target-gated <code>install.sh</code> / <code>install.ps1</code>.</p>
      </div>
    </div>
    <section class="card">
      <h2>Supported Targets</h2>
      <div class="targets">
        <span class="pill">macos-arm64</span>
        <span class="pill">macos-x64</span>
        <span class="pill">linux-x64</span>
        <span class="pill">linux-arm64</span>
        <span class="pill">windows-x64</span>
        <span class="pill opt">windows-arm64 (opt-in)</span>
      </div>
    </section>
    <footer>
      <span>edudar-dev/cli-pack</span>
      <span><a href="https://github.com/edudar-dev/cli-pack">github.com/edudar-dev/cli-pack</a></span>
    </footer>
  </main>
</body>
</html>`;
export default {
  async fetch(request) {
    const url = new URL(request.url);
    if (request.method !== "GET" && request.method !== "HEAD") {
      return new Response("Method Not Allowed", { status: 405 });
    }
    if (url.pathname === "/" || url.pathname === "/index.html") {
      return new Response(request.method === "HEAD" ? null : HTML, {
        status: 200,
        headers: {
          "content-type": "text/html; charset=utf-8",
          "cache-control": "public, max-age=300"
        }
      });
    }
    return new Response("Not Found", { status: 404 });
  }
};