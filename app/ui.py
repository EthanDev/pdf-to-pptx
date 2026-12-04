"""Self-contained browser UI for non-technical team members (no external assets)."""

UI_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <title>PDF to PowerPoint</title>
  <style>
    :root {
      color-scheme: light dark;
      --bg: #f6f7f5;
      --card: #ffffff;
      --text: #112218;
      --muted: #52665a;
      --border: #d5ddd8;
      --accent: #0f6b3a;
      --accent-hover: #0a532c;
      --danger: #a61b1b;
      --warn-bg: #fff8e6;
      --warn-border: #e5c46b;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #0f1612;
        --card: #17211b;
        --text: #eef3ef;
        --muted: #9eb0a5;
        --border: #2a3a30;
        --accent: #229954;
        --accent-hover: #2bb364;
        --danger: #f27474;
        --warn-bg: #2a2414;
        --warn-border: #6e5921;
      }
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
      padding: 2rem 1rem;
    }
    main {
      max-width: 600px;
      margin: 0 auto;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 2rem;
    }
    h1 { margin: 0 0 0.5rem; font-size: 1.5rem; }
    p.subtitle { margin: 0 0 1.5rem; color: var(--muted); font-size: 0.95rem; }
    label { display: block; font-weight: 600; margin-bottom: 0.35rem; font-size: 0.92rem; }
    input[type="password"], input[type="url"] {
      width: 100%;
      padding: 0.65rem 0.75rem;
      border: 1px solid var(--border);
      border-radius: 8px;
      font-size: 0.95rem;
      background: transparent;
      color: inherit;
    }
    .field { margin-bottom: 1.25rem; }
    .hint { color: var(--muted); font-size: 0.84rem; margin-top: 0.35rem; }
    .row { display: flex; align-items: center; justify-content: space-between; gap: 0.75rem; margin-top: 0.45rem; flex-wrap: wrap; }
    .checkbox-label { display: inline-flex; align-items: center; gap: 0.4rem; font-weight: 400; font-size: 0.86rem; color: var(--muted); margin: 0; cursor: pointer; }
    button {
      font: inherit;
      cursor: pointer;
      border-radius: 8px;
      border: 1px solid transparent;
    }
    button.primary {
      width: 100%;
      padding: 0.75rem 1rem;
      background: var(--accent);
      color: #fff;
      font-weight: 600;
      font-size: 1rem;
    }
    button.primary:hover:not(:disabled) { background: var(--accent-hover); }
    button.primary:disabled { opacity: 0.6; cursor: not-allowed; }
    button.link-btn {
      background: none;
      color: var(--muted);
      font-size: 0.84rem;
      padding: 0.15rem 0.3rem;
      text-decoration: underline;
    }
    .status {
      margin-top: 1.5rem;
      padding: 1rem 1.1rem;
      border-radius: 8px;
      border: 1px solid var(--border);
    }
    .status[hidden] { display: none; }
    .status.error { border-color: var(--danger); color: var(--danger); }
    .download-btn {
      display: inline-block;
      margin-top: 0.75rem;
      padding: 0.65rem 1.1rem;
      background: var(--accent);
      color: #fff;
      text-decoration: none;
      border-radius: 8px;
      font-weight: 600;
    }
    .download-btn:hover { background: var(--accent-hover); }
    .warnings {
      margin-top: 0.9rem;
      padding: 0.75rem 0.9rem;
      background: var(--warn-bg);
      border: 1px solid var(--warn-border);
      border-radius: 6px;
      font-size: 0.86rem;
    }
    .warnings ul { margin: 0.35rem 0 0 1.2rem; padding: 0; }
    .meta { color: var(--muted); font-size: 0.88rem; margin-top: 0.5rem; }
  </style>
</head>
<body>
  <main>
    <h1>PDF to PowerPoint</h1>
    <p class="subtitle">Turn a PDF from Google Drive (or any HTTPS link) into an editable PowerPoint deck.</p>

    <form id="convert-form">
      <div class="field">
        <label for="token">Team API Token</label>
        <input id="token" name="token" type="password" autocomplete="off" required placeholder="Paste the token from 1Password">
        <div class="row">
          <label class="checkbox-label">
            <input id="remember" type="checkbox" checked> Remember on this browser
          </label>
          <button id="clear-token" type="button" class="link-btn">Clear saved token</button>
        </div>
      </div>

      <div class="field">
        <label for="pdf-url">PDF Link</label>
        <input id="pdf-url" name="url" type="url" required placeholder="https://drive.google.com/file/d/.../view">
        <div class="hint">Files in the <strong>Biscotte</strong> Shared Drive work directly with a normal Drive link — no need to set "Anyone with the link".</div>
      </div>

      <button id="submit-btn" class="primary" type="submit">Convert to PowerPoint</button>
    </form>

    <section id="status" class="status" aria-live="polite" hidden></section>
  </main>

  <script>
    const TOKEN_KEY = 'pdf_to_pptx_token';
    const form = document.getElementById('convert-form');
    const tokenInput = document.getElementById('token');
    const rememberInput = document.getElementById('remember');
    const clearBtn = document.getElementById('clear-token');
    const urlInput = document.getElementById('pdf-url');
    const submitBtn = document.getElementById('submit-btn');
    const statusBox = document.getElementById('status');

    try {
      const saved = localStorage.getItem(TOKEN_KEY);
      if (saved) tokenInput.value = saved;
    } catch (_) {}

    clearBtn.addEventListener('click', () => {
      tokenInput.value = '';
      try { localStorage.removeItem(TOKEN_KEY); } catch (_) {}
      statusBox.hidden = true;
    });

    function showError(msg) {
      statusBox.className = 'status error';
      statusBox.replaceChildren();
      const strong = document.createElement('strong');
      strong.textContent = msg;
      statusBox.appendChild(strong);
      statusBox.hidden = false;
    }

    function showWorking(msg) {
      statusBox.className = 'status';
      statusBox.replaceChildren();
      const p = document.createElement('div');
      p.textContent = msg;
      statusBox.appendChild(p);
      statusBox.hidden = false;
    }

    function showDone(job, token) {
      statusBox.className = 'status';
      statusBox.replaceChildren();

      const title = document.createElement('strong');
      title.textContent = 'Ready! Your PowerPoint deck is converted.';
      statusBox.appendChild(title);

      const rep = job.report || {};
      const meta = document.createElement('div');
      meta.className = 'meta';
      const mb = job.size_bytes ? (job.size_bytes / 1000000).toFixed(2) + ' MB' : '';
      const parts = [];
      if (rep.pages != null) parts.push(rep.pages + ' pages');
      if (rep.text_boxes != null) parts.push(rep.text_boxes + ' editable text boxes');
      if (mb) parts.push(mb);
      meta.textContent = parts.join(' · ');
      statusBox.appendChild(meta);

      const actions = document.createElement('div');
      actions.className = 'row';
      const link = document.createElement('a');
      link.className = 'download-btn';
      link.href = job.pptx_url;
      link.target = '_blank';
      link.rel = 'noopener';
      link.textContent = 'Download PowerPoint (.pptx)';
      actions.appendChild(link);

      const refresh = document.createElement('button');
      refresh.type = 'button';
      refresh.className = 'link-btn';
      refresh.textContent = 'Get fresh link';
      refresh.addEventListener('click', async () => {
        refresh.disabled = true;
        try {
          const r = await fetch('./jobs/' + encodeURIComponent(job.job_id), {
            headers: { 'Authorization': 'Bearer ' + token }
          });
          if (!r.ok) throw new Error('Could not refresh link.');
          const fresh = await r.json();
          if (fresh.pptx_url) link.href = fresh.pptx_url;
        } catch (err) {
          showError(err.message || 'Could not refresh link.');
        } finally {
          refresh.disabled = false;
        }
      });
      actions.appendChild(refresh);
      statusBox.appendChild(actions);

      const note = document.createElement('div');
      note.className = 'hint';
      note.textContent = 'Download links expire after 15 minutes (files stay available for 24 hours). Always review the slides in PowerPoint or Google Slides before sending to a client.';
      statusBox.appendChild(note);

      if (Array.isArray(rep.warnings) && rep.warnings.length) {
        const warnBox = document.createElement('div');
        warnBox.className = 'warnings';
        const warnTitle = document.createElement('strong');
        warnTitle.textContent = 'Notes from converter:';
        warnBox.appendChild(warnTitle);
        const ul = document.createElement('ul');
        for (const w of rep.warnings) {
          const li = document.createElement('li');
          li.textContent = w;
          ul.appendChild(li);
        }
        warnBox.appendChild(ul);
        statusBox.appendChild(warnBox);
      }

      statusBox.hidden = false;
    }

    async function pollJob(jobId, token) {
      for (let i = 0; i < 150; i++) {
        await new Promise((r) => setTimeout(r, 2000));
        const res = await fetch('./jobs/' + encodeURIComponent(jobId), {
          headers: { 'Authorization': 'Bearer ' + token }
        });
        if (res.status === 401) throw new Error('Invalid API token. Double-check the token from 1Password.');
        if (!res.ok) throw new Error('Could not check conversion status (HTTP ' + res.status + ').');
        const job = await res.json();
        if (job.state === 'done') return job;
        if (job.state === 'failed') throw new Error(job.error || 'Conversion failed.');
        showWorking('Converting slides… (' + job.state + ')');
      }
      throw new Error('Conversion timed out. Please try again.');
    }

    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const token = tokenInput.value.trim();
      const url = urlInput.value.trim();
      if (!token || !url) return;

      try {
        if (rememberInput.checked) localStorage.setItem(TOKEN_KEY, token);
        else localStorage.removeItem(TOKEN_KEY);
      } catch (_) {}

      submitBtn.disabled = true;
      showWorking('Starting conversion (fetching PDF)…');

      try {
        const res = await fetch('./convert', {
          method: 'POST',
          headers: {
            'Authorization': 'Bearer ' + token,
            'Content-Type': 'application/json'
          },
          body: JSON.stringify({ url, font_policy: 'poppins' })
        });
        const body = await res.json().catch(() => ({}));
        if (res.status === 401) throw new Error('Invalid API token. Double-check the token from 1Password.');
        if (!res.ok) throw new Error(body.detail || 'Could not start conversion (HTTP ' + res.status + ').');

        showWorking('Converting slides…');
        const done = await pollJob(body.job_id, token);
        showDone(done, token);
      } catch (err) {
        showError(err.message || 'Something went wrong.');
      } finally {
        submitBtn.disabled = false;
      }
    });
  </script>
</body>
</html>
"""
