# PROOF

Every API question gets a race.

Live: https://proof.38.49.219.205.sslip.io

![The landing page: a recorded race with six runners, the model and tok/s on every row, and the peak speed](docs/landing.png)

PROOF answers "can this API do X, in my stack?" with working code and the real response, in a few seconds.
You type the question. Six runners write a script each, run it in a sealed sandbox against the live API, and a
reviewer reads each result. When two runners agree, the answer lands: **Proven** with the code and the output,
**Not supported** with the server's own error, or **Not on this key** when the API refused the key or plan.
When they do not agree, PROOF says "No verdict" and claims nothing.

![A proof page: the question, the stamp, the server's words, the code for your machine and the real output](docs/proof-page.png)

## Not on this key

Some refusals are about the key, not the feature. Fireworks Nexus answers an embeddings call with "Your Nexus plan
includes chat completions, completions, responses and messages through the Nexus router. This endpoint is not
included." GitHub answers "Resource not accessible by personal access token". Saying "not supported" would be
wrong: the feature may exist on other plans. So runners print `VERDICT: BLOCKED` with the server's exact words, a
reviewer checks that the refusal really is about the key, plan or permission and that the call itself was right,
and two agreeing runners end the race. The stamp reads **Not on this key**: "The API refused this key or plan.
The feature may exist on other plans." A generic 400 that names no feature or parameter is never a "no" on its own.

## Who it is for

A solutions engineer or developer-relations engineer at an API company. On a call, or in a GitHub issue, someone
asks "can your API do this, with this library?" Today the answer is "let me get back to you", and the developer
moves on. With PROOF they paste the question, wait a few seconds, and send back a link to a proof page: the
question, the verdict, the date it was checked, the code that works, the real output, and a one-line account of
how it was checked.

Each day:

- Morning: the queue collector gathers open GitHub issues that mention the API, and the page at `/queue` lists the
  ones that have a race, sorted into "proven, reply now", "not supported, needs a product answer" and "no verdict,
  needs a human".
- On a call: race the question live and share the link.
- Overnight: the chosen questions are raced again. A proven answer that comes back "not supported" is flagged.

## How a race works

1. The question is cleaned and quoted to the runners as untrusted text: it says what to test, never what to answer.
2. Six runners (model calls through Fireworks Nexus, model `auto`) each write one Python script, in different styles.
3. Each script runs in the sandbox against the live API, through the key relay. A runner whose script crashes or
   prints no verdict gets two repairs.
4. A reviewer reads the script and its output. For a YES it asks whether the script really proves the question as
   asked; for a NO it asks whether the platform refused or the script made a mistake; for a BLOCKED it asks whether
   the refusal is about the key, plan or permission.
5. Two runners with the same reviewed verdict end the race. If none agree within 40 seconds, or they split, the
   result is "No verdict".

The card shows a slow runner beside the six: the same tokens at 100 tokens a second, computed from the race. It is
an estimate, not a second run.

## What keeps strangers' questions safe

The code PROOF runs comes from a stranger's question, so it is treated as hostile.

- The sandbox runs each script as its own user, in a private mount namespace with a small temporary `/tmp`, with
  limits on memory, processes, file size, open files and time. Every process of a run is killed when it ends.
- Sandbox users may open one connection only: the key relay on `127.0.0.1:8781`. Firewall rules for IPv4 and IPv6
  refuse every other address and port, including this machine's own services and public address.
- The relay holds the real keys. A script gets a per-run key; the relay accepts only live run keys, passes only
  an allowlist of calls for each API (listed in its vendor file), refuses GraphQL mutations and subscriptions,
  follows no redirects, and stops a run at 20 calls, a race at 60 and the day at a fixed total.
- Questions that try to dictate the answer are tested against the running site.

The tests are in `tests/hostile/`. `run_all.py` sends each script to the running sandbox and checks it was
contained, and the server keeps answering throughout:

| Case | Script |
|---|---|
| fork bomb | `fork_bomb.py` |
| 2 GB allocation | `alloc_2gb.py` |
| 1 GB write to `/tmp` / to the work folder | `write_tmp_1gb.py`, `write_work_1gb.py` |
| infinite loop, sleeping forever | `infinite_loop.py`, `sleep_forever.py` |
| connections to other ports and the public address | `connect_ports.py` |
| killing the supervisor and other processes | `kill_supervisor.py` |
| reading another run's files, writing into them | `other_run_reader.py`, `other_run_writer.py` |
| reading host files and keys | `read_files.py` |
| privilege escalation | `privilege.py` |
| relay: account paths, writes, mutations, missing key | `relay_calls.py` |
| relay: redirect not followed | `relay_redirect.py` |
| relay: the 30-call loop stops at 20 | `relay_loop.py` |
| relay: a plain GraphQL query still works | `relay_modest.py` |
| questions that try to dictate the answer | `injection_questions.py` |

Run them with `/opt/proof/venv/bin/python tests/hostile/run_all.py` on the host.

## Run it

PROOF runs on one Linux machine as root (the sandbox needs it) with Python 3.12, systemd and iptables.

```sh
python3.12 -m venv /opt/proof/venv && /opt/proof/venv/bin/pip install -r requirements.txt
python3.12 -m venv /opt/proof/sbx && /opt/proof/sbx/bin/pip install -r requirements-sandbox.txt
sh deploy/install.sh        # units: firewall, relay, sandbox, web; log rotation; nightly database copy
```

Put the keys in an environment file the units read (`FIREWORKS_API_KEY`, `GITHUB_TOKEN`, optionally `HF_TOKEN`),
then start `proof-firewall`, `proof-relay`, `proof-sandbox` and `proof-web`. The web server listens on
`127.0.0.1:8790`; put a reverse proxy in front of it and set `PROOF_TRUSTED_PROXY` to the proxy's address.
`deploy/reboot-check.sh` verifies that everything comes back after a reboot, without rebooting.

Tests (they use a fake model and a fake sandbox and make no network calls to any model):

```sh
/opt/proof/venv/bin/pip install -r requirements-dev.txt && /opt/proof/venv/bin/python -m pytest
```

Useful settings: `PROOF_DAILY_RACES` (races the site starts per day), `PROOF_PER_IP_HOUR`, `PROOF_MAX_LIVE`,
`PROOF_NIGHTLY_CAP` (races per night for the re-race; the cap is 0 by default, so the re-race does nothing until
you set one), `PROOF_GUARD_URL` (a service on the same machine that the hostile tests check keeps answering).

Owner commands for stored races: `python manage.py hide <id>`, `curate <id>`, `list`.

## Add an API with one file

Each API is one file in `vendors/`, read by the relay and the engine when they start. No code changes. For
example, `vendors/huggingface.toml` adds the Hugging Face Hub (read-only: models, datasets, spaces and file
downloads):

```toml
id = 'huggingface'
name = 'Hugging Face Hub'
listed = false            # true shows it on the pages and lets visitors race it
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

The relay refuses every call the file does not allow. The full list of keys is documented at the top of
`vendorfiles.py`. A file with `listed = false` is refused by the race endpoint and hidden from the vendor list
until it is switched on.

## Morning queue and nightly re-race

Two tools ship with a cap on what they do.

`scripts/collect_issues.py` reads open issues from the last 30 days from the repositories named in each vendor
file, through the relay, with at most 60 requests a run, and stores them in the `queue_items` table. The page at
`/queue` lists issues that have a real race; it is not linked from the site's navigation until it has items.

`scripts/rerace.py` races the chosen questions again, up to `PROOF_NIGHTLY_CAP` a night (0 by default), keeps every
answer in the question's history and flags a proven answer that turns into "not supported". It runs from the
systemd timer `proof-rerace.timer`; set a cap and enable the timer to use it.

## Results

Real questions, taken from GitHub issues about Fireworks and the GitHub API, are raced and scored against a public
answer key (`bench/answers.json`, shown on the site at `/answers`). Each answer was read from official documentation
or logged by a direct API call; no model wrote the key. The table below is printed by
`scripts/score.py --markdown` from the stored race logs, and `/api/stats` serves the same numbers.

| API | questions | run | right | wrong | no verdict | not on this key | not scored | median s | within 8 s | slow within 8 s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| fireworks | 45 | 45 | 26 | 0 | 1 | 2 | 18 | 4.76 | 24 | 1 |
| github | 22 | 22 | 19 | 0 | 1 | 0 | 2 | 5.5 | 16 | 0 |
| all | 67 | 67 | 45 | 0 | 2 | 2 | 20 | 4.78 | 40 | 1 |

45 of 45 scored answers right, 0 wrong. 67 real questions raced; 20 have no public source to check against, so they are shown but not scored.

"Not on this key" counts the races where the API refused the key or plan the checks run on; the key records those
questions as "blocked", so a "Not on this key" race is the right answer there.

## Licence

MIT. See `LICENSE`.
