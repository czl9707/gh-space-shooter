# Web app

A static site that turns a GitHub contribution graph into an animation in the visitor's browser.

```
Browser (GitHub Pages) ── username ──▶ Cloudflare Worker (holds the token) ──▶ GitHub API
Browser: gh_space_shooter in WebAssembly ──▶ GIF, WebP or SVG
```

The browser runs the same Python code as the command line tool, on a build of CPython, Pillow, FreeType and libwebp that has only what this code needs. There is no file system, compiler or garbage collector in it.

## How the runtime is made

`runtime/build.sh` does these steps:

1. **Drop unused Python code.** `shake.py` follows every reference from the entry point and leaves out the rest, also inside the standard library and Pillow. `bundle.py` compiles what is left into `app.bin`.
2. **Drop C code by name.** Python finds C functions through tables of names. `prepare.py` removes the entries for names that never occur in the bundled Python code, so the linker can drop the functions.
3. **Compile and link** with link-time optimisation.
4. **Split by use.** `profile.mjs` renders a varied set of graphs and records which functions run. Those go into `runtime.wasm`. All others, such as error handling, go into `rare.wasm`, which the page downloads only if it needs one of them.

Steps 1, 2 and 4 follow the code by themselves. Three lists hold decisions that a program cannot make, because no program can prove in general that code never runs:

- `cuts.txt` for Python functions and `c-cuts.txt` for C functions that cannot run here, although something refers to them
- `src/stand_ins/` with small replacements for large standard modules

After a change that needs something from these lists, the tests fail, or rendering stops with an error that names it. Remove it from the list then. A cut that no longer matches any function stops the build, which matters when you update CPython or Pillow.

To find more Python functions that never run, build with `AUDIT=1` and start `node web/runtime/audit.mjs <runtime-dir>`.

Two limits follow from this: text outside Latin-1 has no upper or lower case, and memory in reference loops stays in use until the page closes.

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
