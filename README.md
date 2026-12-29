# Blooter

**Blood + Router** · Adaptive Markdown extraction for Hermes Agent.

Experimental Linux x86-64 extraction provider for Hermes Agent profiles. No support commitment; external PRs and issues are disabled. Not affiliated with Hermes, Blood or Firecrawl. No hosted service or API keys included.

Blood chooses whether to try the fast path, then checks source coverage, paragraph anchors, challenges and ordered normalized table rows. The adapter gives each direct download a four-second wall-clock budget and terminates the fetch subprocess on expiry. This trades connection reuse for isolation. Python handles policy, HTTPS, DOM normalization, bounded per-host history and fallback. The separate [firecrawl-blood](https://github.com/kllymx/firecrawl-blood) executable runs in offline file mode under bubblewrap. Only the subprocess is isolated; the adapter itself runs in Hermes. The configured fallback can send URLs to an external provider. Use only for public information, not credentials or confidential URLs.

Named profiles can link `apps/blood-router/runtime` to the qualified default app and use their own `mode`, `fallback-provider` and `counts.db`. Link the installed plugin into each profile and enable it before selecting `blood-router`. Unmatched direct passes are counted per URL under `other/bypass`, without logging the host.

Scope: dated Guardian business and society articles, GOV.UK government pages, Bank of England monetary policy minutes, Gilead and Vera releases, BioSpace FDA news, Stock Target Advisor blog, selected Python library, Kubernetes concepts, Rust book, public GitHub repository landing pages, English Wikipedia articles, Apple Newsroom releases and Federal Reserve releases. Direct SEC EDGAR filing HTML requires local identification (below). This is not a general crawler. Query strings, fragments, other hosts and other formats go to your existing provider. No redirect following by the fast path. A refusal from the direct client is not retried through another provider. Numeric punctuation and table cell boundaries are not independently verified; do not use extracted financial data as an authoritative record.

For each supported hostname the router remembers at most eight recent outcomes, not page bodies or URLs. Three consecutive misses or at least half misses after five observations send traffic to the baseline until ten minutes after the last sample. Bypass traffic does not extend the timeout. The next eligible request probes again. Aggregate counters are separate. This heuristic never adds hosts or changes validation thresholds.

## Setup

Use a clean trusted checkout. Requires Linux x86-64 with user namespaces, bubblewrap, util-linux, Python 3.11+, systemd user units for optional automation, Blood 0.0.22 installed at `~/.blood/bin/blood`, and Hermes Agent with the web provider registry. The plugin uses internal Hermes policy and cancellation imports: validate after each Hermes update. Ensure your existing Firecrawl provider works first. Configure its credentials and endpoint locally through Hermes, never in the checkout. Do not commit your Hermes config, environment, state, binaries or logs.

1. Install the converter separately. It is AGPL-3.0, not bundled here. Review the [upstream release and license](https://github.com/kllymx/firecrawl-blood/releases/tag/v0.3.0). This example targets a new installation:

```sh
set -eu
app="$HOME/.hermes/apps/blood-router"
mkdir -p "$app"
curl -fsSL https://github.com/kllymx/firecrawl-blood/releases/download/v0.3.0/fcb-linux-x86_64 -o "$app/fcb.new"
printf '%s  %s\n' f4d067758f9349d96ba23b2f5e7ed0e4d8ec27d97313439eebbefcf288015954 "$app/fcb.new" | sha256sum -c -
chmod 500 "$app/fcb.new"
mv "$app/fcb.new" "$app/fcb"
```

2. The fallback defaults to `firecrawl`. For another installed Markdown provider, put its registered name alone in `~/.hermes/apps/blood-router/fallback-provider`. Do not point back to this router. To opt into direct SEC requests set `BLOOD_ROUTER_SEC_AGENT` in your local Hermes environment to your real organization followed by a space and contact email. This identifies you to the SEC. Without it, normal fallback rules apply. Respect [SEC access guidelines](https://www.sec.gov/about/developer-resources); this adapter limits direct SEC attempts to one per second per installation, not across machines or other clients.

3. From the checkout, run the installer. It replaces deployed plugin sources and builds only approved policy sources. It does not change credentials, update the compiler or enable the provider. Requires 15 GiB free on root and 3 GiB free on working filesystems as conservative safety margins. If validation fails, leave the existing backend selected.

```sh
systemd-run --user --scope -p MemoryMax=2G -p MemorySwapMax=0 bash install.sh
hermes plugins validate "$HOME/.hermes/plugins/web-blood-router"
hermes plugins enable web-blood-router --no-allow-tool-override
hermes config set web.extract_backend blood-router
printf 'shadow\n' > "$app/mode"
```

4. Start a fresh Hermes session after configuration changes. In shadow mode the candidate is evaluated but the fallback supplies content. Run `python integration.py` using the managed Hermes interpreter with Hermes on PYTHONPATH. Inspect `counts.db` locally. Set `mode` to `on` to serve accepted results or `off` to bypass. For a full rollback select your former extraction backend and restart the session; cached results may otherwise remain.

5. Optional: `mkdir -p ~/.config/systemd/user && cp systemd/blood-router-qualify.* ~/.config/systemd/user/`, then `systemctl --user daemon-reload && systemctl --user enable --now blood-router-qualify.timer`. This checks the **installed** compiler every six hours. It does not download updates. A changed compiler triggers check, release tests, build and sandbox fixtures before an atomic manifest switch. Inspect `journalctl --user -u blood-router-qualify.service`. To upgrade source, review the new revision, rerun the installer and revalidate. Do not edit installed copies.

## Development

Run `python3 -m unittest test_history test_deadline`, then `cd engine && blood check && blood test --release && blood build --release -o ../policy-local`. After reviewing intentional policy changes, regenerate the fingerprint from the repository root with `python3 -c 'import refresh; print(refresh.source_id())' > approved-source`. CI verifies this consistency check; it is not a signature. GitHub-hosted CI tests native policy and SQLite history without credentials. Live extraction and Hermes integration require a configured local installation.

## Opt-in policy adapters

The standalone Python modules at the checkout root share the qualified policy and a separate
`policy-telemetry.db`. They do not replace the installed extraction provider, change its history,
or register a search provider. Pass a private state directory to `Telemetry`, and call
`PolicyEngine.qualified(directory)` with a release manifest and approved binary. Missing artifacts
select conservative Python decisions. Invalid manifests, digests and unexpected native responses
are errors. The Python extraction fallback delegates to the baseline.

- `PolicyEngine.extract` takes a sanitized public URL, a candidate returning the nine normalized
  check fields and content, a baseline callback and telemetry. The caller owns access checks.
- `SearchPolicy.search` takes a query and primary, fallback and baseline callbacks. The native
  policy receives eligibility, recent outcomes, result and topical counts and a spam flag.
- `MemoryPolicy.route` takes the query and structural `Signals`. Supply trusted ownership and
  cue tables to `classify`, or generate the signals in the application. Only an ambiguous result
  invokes an optional classifier, before retrieval. It must return a JSON string with schema
  version 1, a boolean memory decision, kind, lanes and confidence. Invalid or late responses
  abstain, with a 60 second pause. The caller must bound its own network transport.
- `MemoryPolicy.collect` accepts a lane callback yielding `Evidence` and a per-session set of
  content digests. No matching name requirement means `named_match=True`. Historical evidence
  conflicting with current sources gets a warning. The 7,500 character limit includes framing.
  The wire group for both non-wiki sources is intersected with healthy lanes before retrieval.
- `Telemetry(directory, shadow=True)` records observations without refreshing the live window.
  Each policy lane keeps at most eight outcomes, expiring after 600 seconds of inactivity.
  Only fixed categories and integer durations are recorded. The original plugin metrics are unchanged.

Run `POLICY_BINARY="$PWD/policy-local" python3 -m unittest -v test_policy` after building
to include the sandboxed contract checks. The tests require no service accounts.
