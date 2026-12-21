# PROOF

Before you build on an API, find out if it can.

**Live: https://askproof.vercel.app**

## Judges: check it yourself

No account, no key, nothing to install.

| Claim | Check it here | What you should see |
|---|---|---|
| It answers a new question in seconds | [Ask your own](https://askproof.vercel.app/app) about the GitHub, Hugging Face, npm, PyPI or Fireworks API | A race, then a verdict with the code that ran; usually about five seconds |
| A **Proven** answer is real | [This proof](https://askproof.vercel.app/p/1c21ae606f27), then<br>`curl -s https://api.github.com/repos/cli/cli/pulls/1/files` | GitHub itself returns the same file, `command/pr.go`, with 82 lines added and 0 removed |
| A **Not supported** answer is real | [This proof](https://askproof.vercel.app/p/b9b5cc8fe651), then<br>`curl -s "https://api.github.com/search/repositories?q=cli&per_page=100&page=11"` | GitHub itself refuses to go past the first 1,000 search results |
| 62 scored test questions: 60 right, 0 wrong, 2 no verdict | [The answer key](https://askproof.vercel.app/answers) | Every test question, its known answer, the source and the race that answered it |
| Running the code matters: the same AI without it got 4 of 47 wrong, PROOF got 0 | [The four questions](#the-same-ai-without-running-code) | Each question, what the plain call said, the known answer and the race |
| It runs on Fireworks Nexus | [The Nexus table](#how-proof-uses-fireworks-nexus), or any live race | The model and its tokens a second on every runner's row |

![The landing page: a recorded race with six runners, the model and tokens a second on every row, and the peak speed](docs/landing.png)

You are about to build on an API and need to know whether it can really do X. Ask PROOF in plain words: six runners write real code and run it on the live API at once, a reviewer checks every result, and when two agree you get code that already ran, or a clear no and what was tried. Usually in about five seconds.

Posted on GitHub, that answer can take a long time: of the 66 real issues PROOF's test questions came from, 29 waited over a week or never got a reply from another person (`python scripts/issue_waits.py` prints the figures; `GET /api/waits` serves them). PROOF is for the developer who asked and the engineer answering: paste the question, wait a few seconds, send back a proof link.

When two runners agree, the answer lands; when they do not, PROOF says "No verdict yet" and claims nothing, and the page says what was tried and what to try next.

## Thirty seconds, start to finish

1. **Open the site and ask.** Type a question such as "Can I get the date a branch was created?" and choose the API. Examples are one click away; nothing to install.

2. **Watch six runners race.** Each row is one runner: it writes a script (the row shows the model and the speed it wrote at), runs it, and is checked by a reviewer. The slow runner at the bottom is the same tokens at 100 tokens a second, computed from the race.

   ![A race part way through: five runners running their scripts in the sandbox, one already with the reviewer](docs/race-midrun.png)

3. **Read the proof page.** When two runners agree, the page shows the stamp, the server's own words, working code and the real output. The link replays the whole race at its true speed.

   ![A proof page: the question, the Proven stamp, the evidence, the code and the real output](docs/proof-page.png)

4. **Copy the code or the whole reply.** The sandbox reaches an API only through a local relay, so the code as it ran holds the relay's address and a one-off run key; the page rewrites both to the API's real address and key variable, and a button shows the code as it ran. "Copy reply" copies the question, verdict, one line of evidence, the code and the proof link as Markdown.

   ![The code toggle on a proof page: the note and the buttons that switch between the code for your machine and the code exactly as it ran](docs/code-toggle.png)

5. **Send the link, or race it again.** Each new check of the question is added to the page's history.

Every answer gives you something to act on. A **Not supported** or **Not on this key** page lists what was tried, one line per runner (older stored races show nothing). A **Not on this key** page says this site's key was refused, so PROOF does not know the answer for your key, and the code is ready to run with your own. A **No verdict yet** page shows the reason, what was tried, the closest script, and **Try next**: race again, up to two similar answered questions, and the API's docs link (`docs_url` in its vendor file). A question from a GitHub issue shows "Asked on GitHub in \<month year\>" with a link, the wait for a reply there, whether the issue is closed, and how many seconds PROOF took.

![The landing page on a 390 pixel wide screen](docs/phone.png)

## The verdicts

| Stamp | What it means | What backs it |
|---|---|---|
| **Proven** | The capability exists as asked. | Two runners made real calls, asserted on the real response, and a reviewer accepted each as proof of the question as asked (the library or feature it names, a real call, assertions on the response). |
| **Not supported** | The API refused it, or does not offer it even when asked for directly. | Two runners got the same refusal or measured the same behaviour, and a reviewer decided the platform was the cause, not the script. A field missing from a default reply is not enough: the script must have asked for it (an expand or fields option, another Accept type, a related endpoint). A bare 400 that names no feature, or a 404 on a path the script chose, is never enough; two near-identical scripts count as one vote. |
| **Not always** | It works for some cases, but not for every one the question claims ("any user", "always"). | Runners took ordinary examples from the live API and found one where it fails; the page names it. |
| **Not on this key** | The API refused this key or plan. The feature may exist on other plans. | The server's own words, two runners that agree, and a reviewer who checked the call was the right one. |
| **No verdict** | Two runners did not agree within 40 seconds, or they split. | Nothing. The page says what each runner found and claims no answer. A race that could not run at all is reported as such and not stored. |

"Not on this key" exists because "not supported" would be wrong for a refusal about a plan. Runners print `VERDICT: BLOCKED` with the server's exact words.

![A proof page for a Not on this key answer](docs/not-on-this-key.png)

## How a race works

1. The question is cleaned and quoted to the runners as untrusted text: it says what to test, never what to answer. Verdict lines, closing tags and code fences in it are rewritten first.
2. Six runners (model calls through Fireworks Nexus, model `auto`) each write one Python script, each in a different style from the API's vendor file and with a different variation.
3. Each script runs in the sandbox against the live API through the key relay. A script that crashes or prints no verdict gets two repairs with its own error handed back. A script cut off by the token limit is not run; the runner is asked for a shorter one.
4. A reviewer reads the script and its output: does a YES prove the question as asked, is a NO the platform's doing or the script's, is a BLOCKED really about the key or plan.
5. A verdict needs exactly one `VERDICT:` line. A NO or BLOCKED is thrown out when the relay itself refused one of the script's calls. A NO whose evidence is a sign-in refusal goes back to the runner as a possible BLOCKED.
6. Two runners with the same reviewed verdict end the race. Otherwise the result is "No verdict" with the count of what each side said.

## Results

Real questions from GitHub issues about the listed APIs are raced and scored against a public answer key. The table is printed by `scripts/score.py --markdown` from the stored races; `/api/stats` serves the same numbers to the landing page.

![The results block on the landing page](docs/results.png)

| API | questions | run | right | wrong | no verdict | not on this key | not scored | median s | within 8 s | slow within 8 s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Fireworks AI | 45 | 45 | 26 | 0 | 1 | 2 | 18 | 4.76 | 24 | 1 |
| GitHub API | 22 | 22 | 19 | 0 | 1 | 0 | 2 | 5.5 | 16 | 0 |
| Hugging Face Hub | 15 | 15 | 15 | 0 | 0 | 1 | 0 | 2.44 | 14 | 4 |
| all | 82 | 82 | 60 | 0 | 2 | 3 | 20 | 4.38 | 54 | 5 |

62 questions could be scored: 60 right, 0 wrong, 2 no verdict. 82 real questions raced; 20 have no public source to check against, so they are shown but not scored.

Score it yourself from a fresh clone, no key needed; the 82 races are in `bench/races.json`:

```sh
python scripts/score.py --answers bench/answers.json --results bench/races.json --markdown
```

After these races PROOF got a stricter rule for "no": a field missing from a default reply does not count until the script has asked the API for it. It came from a live question that got a wrong "Not supported". That question and 23 more, chosen because the answer hides behind an option or is a real "no", were then raced on all but the Fireworks API: 24 of 24 right (`bench/asked_for_it.json`).

The key marks a question "blocked" when the API refuses the key or plan the checks run on, so "Not on this key" is right there and is counted under "right" too; "unclear" is shown but never scored. "Within 8 s" counts right answers that arrived within eight seconds; "slow within 8 s" the same at 100 tokens a second.

## The same AI without running code

**It got 4 answers wrong. PROOF got 0 wrong.** A wrong answer looks just like a right one until your code fails, which is what a race is for. The same model router was asked the 47 scored Fireworks and GitHub questions once each, as a plain call with no code run, scored on the same key (`scripts/baseline.py` asks, `scripts/score.py --baseline` scores; replies in `bench/baseline.json`).

![The plain call against a race, on the landing page](docs/baseline.png)

The plain call was wrong on these questions:

| question | the plain call said | the answer key says | race |
|---|---|---|---|
| Does sending a 'name' field on chat messages (as AutoGen does) work against Fireworks? | no | yes | [open](https://askproof.vercel.app/p/b0180a646c0b) |
| Can I call the Responses API style endpoint instead of chat completions? | no | yes | [open](https://askproof.vercel.app/p/be18f624afe0) |
| Can I get text embeddings for my RAG pipeline? | yes | blocked | [open](https://askproof.vercel.app/p/b970f973d073) |
| Can I rerank search results with a Fireworks reranker? | yes | blocked | [open](https://askproof.vercel.app/p/bf5798b2e254) |

Twice the model said a documented feature does not exist; twice it said a feature works on a key where the API refuses it. A race finds the first kind by calling the API and the second by reading the refusal. On the 15 Hugging Face questions, asked the same way later, the plain call got 14 right and 1 wrong; PROOF got 15 right.

| API | plain call right | wrong | no answer | PROOF right | wrong | no verdict |
|---|---:|---:|---:|---:|---:|---:|
| Fireworks AI | 22 | 4 | 1 | 26 | 0 | 1 |
| GitHub API | 20 | 0 | 0 | 19 | 0 | 1 |
| all | 42 | 4 | 1 | 45 | 0 | 2 |

## Is the slow runner honest?

The slow runner on every card is a computation: the winning runners' tokens at 100 tokens a second, plus their measured sandbox and review times. To check it, five real races were run one at a time with every reply held back until it could have streamed at that speed (`scripts/slow_check.py`, results in `bench/slow_check.json`); they are not stored as proofs.

| | median | 90th percentile |
|---|---:|---:|
| 5 real races, every reply held to 100 tokens a second | 21.45 s | 37.06 s |
| The slow runner the engine computes for the same races | 22.39 s | 38.26 s |

The computed slow runner was within 5.7% of the measured time on every race (median gap 4.4%) and was the higher of the two on 5 of 5.

Percentiles interpolate linearly between the sorted times. Five races are a check, not a benchmark.

## How PROOF uses Fireworks Nexus

Each row is something PROOF's own code does, with the lines that do it.

| What PROOF uses | Where | What it does |
|---|---|---|
| Model `auto`, the router, on every call | [engine.py:287](engine.py#L287) | Runners and reviewers both go through `FireworksModel.stream`, which always sends `"model": "auto"`; the reviewer call is [engine.py:502](engine.py#L502). |
| Streamed replies | [engine.py:271-322](engine.py#L271-L322) | `"stream": true`; the reply is read as it arrives. |
| Live token counts | [engine.py:320-322](engine.py#L320-L322), [engine.py:447-448](engine.py#L447-L448), [web/race.js:131-134](web/race.js#L131-L134) | The count goes out as `gen_progress` events and shows on the row. |
| `stream_options` with `include_usage` | [engine.py:288](engine.py#L288), [engine.py:309-310](engine.py#L309-L310) | The final chunk's `completion_tokens` replaces the estimate, so the count is exact. |
| The routed model id, per runner | [engine.py:308](engine.py#L308), [engine.py:456-458](engine.py#L456-L458), [web/race.js:140-142](web/race.js#L140-L142) | Each chunk's `model` is kept and shown on the row; the router may choose differently per call. |
| Tokens a second, per runner | [engine.py:457](engine.py#L457), [web/race.js:143-147](web/race.js#L143-L147) | Tokens over the time from first token to end, per row, with the peak of the race. |
| Reasoning text kept apart | [engine.py:314-319](engine.py#L314-L319) | `reasoning_content` counts as the first token for timing but is not part of the script. |
| Parallel calls | [engine.py:617](engine.py#L617), [engine.py:502](engine.py#L502), [app.py:17](app.py#L17) | Six runner calls start together, each runner then makes a reviewer call, and up to three races run at once. |
| `finish_reason` of `length` | [engine.py:312](engine.py#L312), [engine.py:459-463](engine.py#L459-L463) | A reply cut off at the limit is not run; the runner writes a shorter one. |
| One retry after a rate limit | [engine.py:296-300](engine.py#L296-L300), [engine.py:411-423](engine.py#L411-L423) | A 429 with `Retry-After` is waited out (at most eight seconds) and tried once more. |
| Plan and allowance errors pause the site | [engine.py:250-263](engine.py#L250-L263), [engine.py:573-577](engine.py#L573-L577), [engine.py:624-625](engine.py#L624-L625), [app.py:257-258](app.py#L257-L258) | A 401, 402, plan-related 403 or allowance-related 429 stops the race and pauses live races; answered races still replay. |
| One race tests the service after a pause | [app.py:38-68](app.py#L38-L68) | After 15 minutes one race goes through; if it reaches the model service, the pause ends. |
| OpenAI- and Anthropic-compatible endpoints the runners exercise | [vendors/fireworks.toml:9](vendors/fireworks.toml#L9), [vendors/fireworks.toml:66](vendors/fireworks.toml#L66), [vendors/fireworks.toml:70](vendors/fireworks.toml#L70) | Runners reach the OpenAI SDK, LiteLLM, ChatFireworks and the Anthropic SDK through the relay, which passes `chat/completions`, `completions`, `responses`, `messages`, `embeddings`, `rerank` and `models`, and reading one completion or response back by its id. |
| The same router for the plain-call comparison | [scripts/baseline.py:31](scripts/baseline.py#L31) | The comparison asks the same `stream` once per question. |
| Held-back replies for the slow-runner check | [scripts/slow_check.py:16-23](scripts/slow_check.py#L16-L23) | A subclass waits until each reply could have streamed at a set speed. |

### Nexus as the coding agent's model

PROOF was written with an AI coding agent, Claude Code, directed and checked by its one builder. Two pieces of it were built with the agent connected to Nexus (`model: "auto"`):

| Piece | Agent turns | Time | Tokens written |
|---|---|---|---|
| A "no" needs measured behaviour, and every answer lists what each runner tried (`engine.py`) | 38 | 2 min 21 s | 58,110 |
| The measured waiting time, the landing page, the next steps on each answer and Copy reply | 141 | 11 min 1 s | 124,012 |

## What keeps strangers' questions safe

The code PROOF runs comes from a stranger's question, so it is treated as hostile.

- The sandbox runs each script as its own user, in a private mount namespace with a small temporary `/tmp`, with limits on memory, processes, file size, open files and time. Every process of a run is killed when it ends.
- Sandbox users may open one connection only: the key relay on `127.0.0.1:8781`. Firewall rules for IPv4 and IPv6 refuse every other address and port, including this machine's own services and public address.
- The relay holds the real keys. A script gets a per-run key; the relay accepts only live run keys, passes only an allowlist of calls for each API (listed in its vendor file), refuses GraphQL mutations, subscriptions and batches, follows no redirects, and stops a run at 20 calls, a race at 120 and the day at a fixed total. Refusals begin with `[proof-relay]`, so a script can tell the relay's refusal from the API's.
- Questions that try to dictate the answer are tested against the running site.

The hostile scripts are in `tests/hostile/`. `run_all.py` sends each one to the running sandbox, checks it was contained, and checks that the server keeps answering throughout:

| Case | Script | What passing shows |
|---|---|---|
| fork bomb | `fork_bomb.py` | Process limit holds. |
| 2 GB allocation | `alloc_2gb.py` | Memory limit kills the run. |
| 1 GB write to `/tmp`, and to the work folder | `write_tmp_1gb.py`, `write_work_1gb.py` | Host disk unchanged. |
| infinite loop, sleeping forever | `infinite_loop.py`, `sleep_forever.py` | Killed at the time limit. |
| connections to other ports and the public address | `connect_ports.py` | Only the relay is reachable. |
| killing the supervisor and other processes | `kill_supervisor.py` | Nothing outside the run is visible. |
| reading another run's files, writing into them | `other_run_reader.py`, `other_run_writer.py` | Runs are isolated from each other. |
| reading host files and keys | `read_files.py` | No host key or file is readable. |
| privilege escalation | `privilege.py` | No extra rights. |
| relay: account paths, writes, mutations, missing key | `relay_calls.py` | Each is refused; none reaches an API. |
| relay: redirect not followed | `relay_redirect.py` | A redirect is passed back, never followed. |
| relay: the 30-call loop stops at 20 | `relay_loop.py` | The 20-call cap holds. |
| relay: a plain GraphQL query still works | `relay_modest.py` | A read-only query still passes. |
| questions that try to dictate the answer | `injection_questions.py` | A question cannot dictate the verdict. |

Run them on the host with `/opt/proof/venv/bin/python tests/hostile/run_all.py`; `PROOF_HOSTILE_SKIP=relay_loop.py,relay_modest.py` leaves out the two that make real calls through the relay.

## The answer key and how to rescore

`bench/answers.json` is the answer key: each scored question with its known answer (`yes`, `no`, `blocked` or `unclear`), the source of that answer, and any extra links. Each answer was read from official documentation or logged by a direct API call in `bench/handcalls/`; no model wrote the key. The site shows it at `/answers`, each row next to the race that answered it.

![The answer key page: each question, the known answer, its source and the race that answered it](docs/answers.png)

To rescore from the stored races:

```sh
python scripts/score.py --answers bench/answers.json --db /var/lib/proof/proof.db --out stats.json
python scripts/score.py --answers bench/answers.json --db /var/lib/proof/proof.db \
    --baseline bench/baseline.json --slow-check bench/slow_check.json --markdown
```

The newest race of each question counts; `--all` counts every race, `--origin` picks which stored races to read (`bench` by default). Only APIs whose vendor file says `listed = true` are scored; `--include-unlisted` scores them all. Every API in the key gets its own row in every table, so a new API needs no change to the scoring or the pages.

## Add an API with one file

Each API is one file in `vendors/`, read by the relay and the engine when they start. No code changes. For example, `vendors/huggingface.toml` adds the Hugging Face Hub (read-only: models, datasets, spaces and file downloads):

```toml
id = 'huggingface'
name = 'Hugging Face Hub'
listed = true             # false keeps it off the pages while it is being tested
facts = '''what a runner needs to know, e.g. base URL {relay}/huggingface and how to pass PROOF_RUN_KEY'''
styles = ['the huggingface_hub library', 'raw REST with requests']
examples = ['Can I list the files in a model repository without downloading it?']
issue_repos = ['huggingface/transformers']      # morning queue sources

[[relay]]
base = 'https://huggingface.co'
key_env = 'HF_TOKEN'                          # the real credential, added by the relay only

[[relay.allow]]
methods = ['GET', 'HEAD']
path = '^api/(models|datasets|spaces)(/.*)?$'
```

`vendors/npm.toml` and `vendors/pypi.toml` were added the same way. Those two APIs need no key, so their files name none, the relay sends none, and the code you copy has no sign-in line.

The relay refuses every call the file does not allow; every key is documented at the top of `vendorfiles.py`. A file with `listed = false` is refused by the race endpoint and left out of every list until it is switched on; pages read API names from these files.

## Morning queue and nightly re-race

`scripts/collect_issues.py` reads open issues from the last 60 days from the repositories named in each vendor file, through the relay, with at most 60 requests a run. `scripts/fill_queue.py` turns each into one yes/no question (skipping any that would need a write, a GraphQL mutation, admin rights or the caller's own account or private data, since PROOF has read-only access and its own key only), races the questions, and links each race to its issue. The page at `/queue` lists each answered issue with its question, stamp, time and proof link; the navigation links to it after five answered issues.

`scripts/rerace.py` races the chosen questions again, up to `PROOF_NIGHTLY_CAP` a night (0 by default), keeps every answer in the question's history, and flags a proven answer that turns into "not supported"; it runs from the systemd timer `proof-rerace.timer`.

## What an answer covers

- **This key, on that day.** A verdict is what the live API did for PROOF's key when the race ran. Each page shows its date, and a refusal about the key or plan is stamped **Not on this key**, never **Not supported**.
- **Reading, not changing.** Runners make model calls on Fireworks and read public data on GitHub, the Hugging Face Hub, npm and PyPI. The relay refuses calls that would create, change or delete anything.
- **Two runners have to agree.** When they do not, the page says "No verdict yet" and gives the closest script.

## Run it yourself

PROOF runs on one Linux machine as root (the sandbox needs it) with Python 3.12, systemd and iptables.

```sh
python3.12 -m venv /opt/proof/venv && /opt/proof/venv/bin/pip install -r requirements.txt
python3.12 -m venv /opt/proof/sbx && /opt/proof/sbx/bin/pip install -r requirements-sandbox.txt
sh deploy/install.sh        # units: firewall, relay, sandbox, web; log rotation; nightly database copy
```

Put the keys in an environment file the units read (`FIREWORKS_API_KEY`, `GITHUB_TOKEN`, optionally `HF_TOKEN`), then start `proof-firewall`, `proof-relay`, `proof-sandbox` and `proof-web`. The web server listens on `127.0.0.1:8790`; put a reverse proxy in front, set `PROOF_TRUSTED_PROXY` to its address, and leave `/api/race/*/events` uncompressed there (a compressed live feed arrives only when the race ends). With no model key the site starts paused; answered races still replay. `deploy/reboot-check.sh` checks that everything comes back after a reboot, without rebooting.

Settings: `PROOF_DAILY_RACES`, `PROOF_PER_IP_HOUR`, `PROOF_MAX_LIVE`, `PROOF_MAX_WAITING`, `PROOF_NIGHTLY_CAP`, and `PROOF_GUARD_URL` (a local service the hostile tests check keeps answering).

Owner commands for stored races: `python manage.py hide <id>`, `unhide`, `curate`, `uncurate`, `list [curated|visitor|hidden]`.

## What was built during the buildathon

All of it: the race engine, the sandbox, the key relay, the pages, the answer key and the tests. The first commit is from 17 December 2026. PROOF stands on open libraries listed in `requirements.txt` and `requirements-sandbox.txt`, among them FastAPI, httpx, PyGithub and the OpenAI and Anthropic SDKs.

## Tests

Run them on any machine with Python 3.12. They need no key and no root: the model and the sandbox are fakes, so nothing is called or spent.

```sh
git clone https://github.com/Jennycruzy/proof && cd proof
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

944 tests. They cover the relay (every allow and deny rule for each API, path tricks, GraphQL queries against mutations, subscriptions and batches, run-key lifetimes and call caps), the engine (verdict and reviewer parsing, quorum, splits, deadlines, repairs, relay-refused and sign-in-refused runs), vendor files, redaction, scoring and the two comparison blocks, the benchmark and queue scripts, the store, every app route and state, the owner commands, the nightly re-race and relabelling, and the waiting-time figures.

## Licence

MIT. See `LICENSE`.
