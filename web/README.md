# Web app

A static site that turns a GitHub contribution graph into an animation in the visitor's browser.

```
Browser (GitHub Pages) ── username ──▶ Cloudflare Worker (holds the token) ──▶ GitHub API
Browser: gh_space_shooter in WebAssembly ──▶ GIF, WebP or SVG
```

The browser runs the same Python code as the command line tool. `runtime/build.sh` compiles CPython, Pillow, FreeType and libwebp into a single WebAssembly file, and leaves out what the renderer does not use:

- C modules listed in `runtime/disabled-modules.txt`, and unused C code through link-time optimisation.
- Python code that nothing reaches. `runtime/shake.py` follows every reference from the entry point and drops the rest. `runtime/cuts.txt` lists library functions it cannot rule out by itself, and `src/stand_ins/` holds small replacements for large standard modules.

If a change needs something that was left out, the tests stop with an error naming it: remove it from `cuts.txt`. `node web/runtime/audit.mjs <runtime-dir>` lists functions that are in the bundle but never ran.

## Build and run locally

You need Node 22 or later, a C compiler, `make` and `curl`. The first build compiles everything from source; later ones reuse the work directory.

```bash
web/runtime/build.sh /tmp/runtime-work /tmp/runtime
RUNTIME_DIR=/tmp/runtime node --test web/test/*.test.js
```

Start the Worker with a GitHub token in `worker/.dev.vars` (`GH_TOKEN=...`), allowing the local page:

```bash
cd worker && npm install && npx wrangler dev --var ALLOWED_ORIGIN:http://localhost:8000
```

Then build the site against it and serve it:

```bash
CONTRIBUTIONS_API_URL=http://localhost:8787 web/build.sh /tmp/runtime /tmp/site
python3 -m http.server 8000 --directory /tmp/site
```

## Deploy

1. Deploy the Worker. Set `ALLOWED_ORIGIN` in `worker/wrangler.jsonc` first if the site is not at `qb20nh.github.io`. The token needs no scopes, as it only reads public data.

   ```bash
   cd worker && npm install && npx wrangler deploy
   npx wrangler secret put GH_TOKEN
   ```

2. In the repository settings, under **Pages**, set the source to **GitHub Actions**. Under **Secrets and variables > Actions > Variables**, add `CONTRIBUTIONS_API_URL` with the Worker's address.
3. Push to `main`, or run the **Deploy web app** workflow by hand.
