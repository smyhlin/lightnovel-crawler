<div align="center">

<img src="https://raw.githubusercontent.com/smyhlin/lightnovel-crawler/dev/res/lncrawl-icon.png" width="104" alt="Ranobe Crawler" />

# Ranobe Crawler

**Curated light novel, web novel, and ranobe crawler for [Ranobe Workspace](https://github.com/smyhlin/ranobe-workspace).**<br>
Headless one-job EPUB engine with cleaned, verified multi-language text-fiction sources.

[![Release](https://img.shields.io/github/v/release/smyhlin/lightnovel-crawler?include_prereleases&label=release&color=4f46e5)](https://github.com/smyhlin/lightnovel-crawler/releases)
[![Sources](https://img.shields.io/badge/sources-catalog-059669)](#source-catalog)
[![Python](https://img.shields.io/badge/python-3.14%20(container)-3776ab?logo=python&logoColor=white)](Dockerfile.workspace)
[![License](https://img.shields.io/badge/license-GPLv3-blue.svg)](LICENSE)

[**Headless Worker**](#headless-worker-docker) ·
[**Source Catalog**](#source-catalog) ·
[**CLI Usage**](#cli-usage) ·
[**What's Changed**](#whats-changed-in-this-fork) ·
[**Changelog**](CHANGELOG.md) ·
[**Upstream**](https://github.com/lncrawl/lightnovel-crawler)

</div>

This fork of [`lncrawl/lightnovel-crawler`](https://github.com/lncrawl/lightnovel-crawler) is maintained strictly for **light novels, web novels, and ranobe** (no manga mirrors, ad-hijack domains, or dead parsers). It packages a **stateless, one-job EPUB engine** for the Ranobe Workspace Worker while keeping a normal development checkout compatible with upstream CLI tools.

---

## Headless Worker (Docker)

Use `Dockerfile.workspace` from the root of the [v4.14.0-ranobe.4 checkout](https://github.com/smyhlin/lightnovel-crawler/tree/v4.14.0-ranobe.4). The wheel and source distribution on [GitHub Releases](https://github.com/smyhlin/lightnovel-crawler/releases/tag/v4.14.0-ranobe.4) retain Python package version `4.14.0`; they do not replace the headless image. Verify both downloads with `sha256sum -c SHA256SUMS` using the checksum file from the same release.

```bash
docker build -f Dockerfile.workspace -t ranobe-lncrawl .
docker run --rm --network none ranobe-lncrawl python -m lncrawl dev check-sources
docker run --rm --network none ranobe-lncrawl python -m lncrawl crawl --help
```

To crawl a novel into a private per-job directory mounted at `/data`:

```bash
job=$(mktemp -d)
docker run --rm --user "$(id -u):$(id -g)" -v "$job:/data" ranobe-lncrawl \
  python -m lncrawl crawl "$URL" -f epub --all
```

To fetch an inclusive chapter range (1-based index in the source's chapter list) using the Worker invocation:

```bash
job=$(mktemp -d)
docker run --rm --user "$(id -u):$(id -g)" -v "$job:/data" ranobe-lncrawl \
  python -m lncrawl crawl --noin --range 5 12 -f epub --rate-limit 1 -- "$URL"
```

- `--first N` and `--last N` are also supported.
- Headless EPUB output defaults to **256 MiB**. Pass `-e WORKSPACE_LN_MAX_OUTPUT_BYTES=134217728` to `docker run` to lower it to 128 MiB. A stricter inherited file limit still applies. Enabling `WORKSPACE_LN_EVENTS` does not change this budget.
- Treat `file_size_limit` as a failed job and retry with a smaller chapter range. `source_blocked` identifies a blocked request, not a missing chapter. Do not publish partial files.
- Output EPUBs are written to `/data/novels/<id>/artifacts/`. Keep the EPUB and remove the temporary job directory afterwards.
- The container ships `/opt/lncrawl/.venv/bin/python` (Python 3.14) on `PATH` and `/opt/lncrawl/sources/_index.json` with **no fixed entrypoint**, **no remote code sync**, and **no interactive prompts, web UI, accounts, mail, translation service, or language server**.
- Per-job storage is isolated to process-local SQLite scratch space via `LNCRAWL_DATA_PATH` and `LNCRAWL_CONFIG`.
- Dependencies for the `workspace` group are locked in `uv.lock`; update them with `uv lock --python 3.14` when crawler imports change.

For Docker Compose, set `build.context` to this checkout and `build.dockerfile` to `Dockerfile.workspace`.

---

## Source Catalog

The table below is a historical snapshot, not the current catalog or a live availability guarantee. The refreshed index in `v4.14.0-ranobe.4` contains 429 crawler records and 336 supported URLs. `dev check-sources` checks local imports, not network reachability.

| Language | Total | Searchable | Highlights |
| --- | ---: | ---: | --- |
| English (`en`) | 370 | 93 | `mvlempyr.io`, `novelbin.com` / `novelbin.cc`, `ranobes.net`, `fanmtl.com`, `novelbuddy.me`, `royalroad.com` |
| Chinese (`zh`) | 24 | 10 | `69shuba.cx`, `czbooks.net`, `ixdzs8.com`, `ixdzs8.tw`, `piaotia.com`, `ptwxz.com`, `quanben.io`, `twkan.cc`, `uukanshu.cc`, `xbanxia.cc` |
| Indonesian (`id`) | 22 | 6 | Includes `indowebnovel.com` / `.id` |
| Multi (`multi`) | 17 | 14 | Cross-language catalogs |
| Russian (`ru`) | 14 | 4 | Includes `ranobelib.me` (supports Bearer token auth) |
| Portuguese (`pt`) | 7 | 5 | Active PT/BR sources |
| French (`fr`) | 7 | 3 | Active FR sources |
| Spanish (`es`) | 6 | 3 | Active ES sources |
| Vietnamese (`vi`) | 5 | 4 | Active VI sources |
| Ukrainian (`uk`) | 4 | 4 | `baka.in.ua`, `zenko.online`, `smakolykytl.site` (+ test mirror) |
| Japanese (`ja`) | 4 | 4 | `ncode.syosetu.com`, `novel18.syosetu.com`, `kakuyomu.jp`, `syosetu.org` |
| Turkish (`tr`) | 4 | 3 | Active TR sources |
| Arabic (`ar`) | 4 | 1 | Active AR sources |
| Korean (`ko`) | 1 | 1 | `novel.naver.com` (`best` & `challenge`) |
| **Total** | **489** | **155** | |

See the [bundled source index](https://github.com/smyhlin/lightnovel-crawler/blob/v4.14.0-ranobe.4/sources/_index.json) for the exact catalog shipped with this release.

---

## What's Changed in This Fork

- **Search Capability Inference (`lncrawl/core/template.py`, `lncrawl/core/legacy.py`):**
  `SoupTemplate.__init_subclass__` and `LegacyCrawler` now automatically infer `can_search = True` when a source defines search hooks/selectors (unless explicitly overridden), fixing previously hidden searchable sources across the index.
- **English (`en`) Cleanup & Domain Migrations:**
  Removed **33 dead, manga-mirror, ad-hijack, and duplicate redirect files** (`bato`, `mangabuddy`, `toonily`, `mangatx`, `lightnovelreader`, `wuxiamtl`, `wuxiapub`, `novelgate`, `lightnovelpub`, `lightnovelworld`, `allnovel`, `readmtl`, `volarenovels`, `readwn`, `fansmtl`, `novelfullme`, and 17 more origin-down parsers). Updated active domains for `mvlempyr.io`, `novelbin.cc` (alongside `novelbin.com`), `ranobes.net`, and `fanmtl.com`.
- **Japanese (`ja`) Upgrades & Additions:**
  Upgraded `syosetu.py` to the official `api.syosetu.com/novelapi/api/` JSON API, fixed `syosetuorg.py` selector typo and `over18=off` cookie handling, and added `kakuyomu.jp` (`__NEXT_DATA__` / `__APOLLO_STATE__`) and `novel18.syosetu.com` (`novel18api` + `over18=yes`).
- **Chinese (`zh`) Repairs, Additions & Cleanup:**
  Repaired `xbanxia.cc`, `piaotia.com`/`ptwxz.com` (`gb18030`, no global header mutation), `ixdzs8.com`/`ixdzs8.tw`, and `ddtxt8.cc`. Added `quanben.io`, `uukanshu.cc`, `czbooks.net`, and `twkan.cc`. Deleted 4 dead files (`daocaorenshuwu`, `uukanshu`, `uukanshu_sj`, `xnunu`) and pruned dead/parked mirrors.
- **Korean (`ko`) Support:**
  Added `sources/ko/navernovel.py` for `novel.naver.com` (`best` and `challenge` listings).
- **Reliable chapter selection and exports (`v4.14.0-ranobe.3`):**
  Preserve reading order and illustrations, reject empty chapters, stop on terminal failures and avoid scanning unrelated volumes during sparse EPUB exports. See the [changelog](CHANGELOG.md) for the output limit and compatibility notes.
- **Streaming EPUB Binding & Cleaner Performance (`v4.14.0-ranobe.2`):**
  Streamed EPUB chapter binding (`lncrawl/services/binder/epub.py`), batched image reads, removal of per-chapter `gc.collect()` stalls, and an optimized HTML cleaner (`lncrawl/core/cleaner.py`) backed by new unit tests (`tests/test_epub.py`, `tests/test_crawl_chapters.py`, `tests/test_reader_ads.py`).
- **Ranobe Workspace Engine Features:**
  Combined chapter intervals into a single EPUB with a 20,000-chapter ceiling, Ukrainian sources (`baka.in.ua`, `zenko.online`, `smakolykytl.site`), multi-proxy session distribution, and metadata-preserving `novelbuddy` search.

---

## CLI Usage

From a local Python checkout (or inside the container):

```bash
# First 10 chapters as EPUB
python -m lncrawl crawl "$URL" --first 10 -f epub

# Specific inclusive chapter range
python -m lncrawl crawl --noin --range 5 12 -f epub --rate-limit 1 -- "$URL"

# Download everything in EPUB and JSON
python -m lncrawl crawl "$URL" --all -f epub json

# Check bundled source integrity
python -m lncrawl dev check-sources
```

---

## Development

```bash
# Regenerate source metadata index (when updating upstream-style index files)
python scripts/index_gen.py

# Run source checks
python -m lncrawl dev check-sources

# Update locked workspace dependencies for Python 3.14
uv lock --python 3.14
```

### Publishing a fork release

Fork releases are published manually to GitHub only. Push the reviewed `v4.14.0-ranobe.N` tag to this fork, then build from a fresh checkout of that exact tag. Do not bump `lncrawl/VERSION`, use `make push-tag`, or publish to PyPI or a container registry.

```bash
set -e
tag=v4.14.0-ranobe.4
repo=smyhlin/lightnovel-crawler
test "$(git rev-parse HEAD)" = "$(git rev-parse "refs/tags/$tag^{commit}")"
dist=$(mktemp -d)
uv build --no-sources --out-dir "$dist"
wheel=lightnovel_crawler-4.14.0-py3-none-any.whl
sdist=lightnovel_crawler-4.14.0.tar.gz
(cd "$dist" && sha256sum "$wheel" "$sdist" > SHA256SUMS)
awk -v version="${tag#v}" '
  index($0, "## [" version "]") == 1 { section=1; next }
  section && /^## \[/ { exit }
  section { print }
' CHANGELOG.md > "$dist/release-notes.md"
test -s "$dist/release-notes.md"
gh release create "$tag" --repo "$repo" --verify-tag --draft \
  --title "Ranobe Crawler $tag" --notes-file "$dist/release-notes.md" \
  "$dist/$wheel" "$dist/$sdist" "$dist/SHA256SUMS"
```

Verify the draft's three assets and checksums before publishing it on GitHub. The upstream tag workflow does not run for Ranobe tags.

---

## License & Attribution

Licensed under the [GNU General Public License v3.0](LICENSE).
Based on [lncrawl/lightnovel-crawler](https://github.com/lncrawl/lightnovel-crawler) by the Lightnovel Crawler Team.
