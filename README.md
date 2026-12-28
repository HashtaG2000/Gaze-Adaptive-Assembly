# Gaze-Adaptive Assembly Instructions

This is a research prototype for a lab study on step-by-step Duplo assembly instructions. A participant repeats the same assembly while a GazePoint GP3 eye tracker records where they look and an observer (and optionally a USB camera) checks every step. After each repetition a **decider** chooses whether the instructions change: a rule engine in one study group, a local LLM in the other. Both get the same data and choose from the same fixed levels, so only the way of deciding differs. A change is applied right away with a short notice; the participant is not asked for feedback.

There are two windows:

| Window | Who | What |
|---|---|---|
| **Participant window** | participant (tracked monitor, fullscreen) | intake, repetitions, change notices and the final questionnaires |
| **Workspace** | experimenter / study designer (second monitor) | a sidebar with **Live**, **Recordings**, **Enrichments**, **Visualizations** and **Downloads** |

Gaze is recorded for every participant, and both deciders always get the same gaze, timing and error data. The study groups are the two **deciders** (`rules` / `llm`, §6a). The earlier `time_only` condition was removed; session files and the export still have a `condition` column, which is always `gaze`.

## Download (no Python needed)

1. Open the repository's **Releases** page on GitHub and download `GazeAdaptiveStudy-<version>-windows.zip`.
2. Unzip it anywhere (e.g. `C:\GazeAdaptiveStudy`).
3. Run `GazeAdaptiveStudy.exe`. `config.yaml` and `data\` next to it stay editable; sessions, logs and
   exports are written into the same folder.

Windows 10/11, 64-bit. The GP3 eye tracker needs Gazepoint Control (Windows). Ollama and the mock
options need no key.

**For maintainers:** pushing a version tag builds and publishes a release automatically
(`.github/workflows/release.yml`: tests → PyInstaller → the app's own `--check --allow-missing-media` → zip; the zip from GitHub has **no study media**, copy `data/media/study/` into its `data/media/` folder):

```powershell
git tag v2.3
git push origin v2.3
```

Participant data (`sessions/`, `logs/`, `exports/`) is excluded by `.gitignore` and must never be committed.

### Versions

| Tag | What changed |
|---|---|
| `v2.4.0` | **Equal data and fail-safe decisions.** Both deciders use gaze as "settled / changing" and share a safety limit (never up before 2 repetitions on a level; after a `down` 4 error-free repetitions first). Both groups wait at least 8 s for the decision. The LLM states the facts first, wrong facts or actions are refused and asked once more, the model is tested before the session, and the participant never waits longer than `llm.decision_timeout_s`. Late errors are included in the decision. Fixed: the whole program could crash from the second participant on (memory clean-up in a worker thread); an observer verdict right after the start of a repetition could get lost. Removed: decider `participant`, Gemini, rules that hide content. New: failure tests and simulated participants (§6g). |
| `v2.3.2` | Pre-flight menu offers only the study deciders `rules` / `llm` (`participant` hidden, code kept). The `time_only` condition is removed: the condition is always `gaze` (no menu). Window logos: eye = participant window and exe, analysis chart = Workspace. |
| `v2.3.1` | CI fix: tests and the release build run without the study media (`--check --allow-missing-media`). |
| `v2.3` | **Study material and error repair.** The supervisor's tasks A and B (real photos and videos) as instruction sets with pre-made levels 0 / 1 / 2 (separate / combined / layers, §6f). The deciders can now also go **down**: errors in 2 repetitions in a row → only the steps with errors are shown more detailed (*repair*); errors again → the whole level one step down; 2 error-free repetitions → the repair is undone (§6a). New LLM prompt. Study export: level path in the Runs sheet. End questionnaires: usage questionnaire removed; NASA-TLX and SUS in simple English. |
| `v2.2.3` | LLM temperature 0 (reproducible decisions in the LLM group). Restored Ollama settings that were missing from `config.yaml`: `num_ctx` 16384, `timeout_s` 300, step checker `qwen3.5:9b`. |
| `v2.2.2` | Rule engine: the extra stable repetitions for slow participants are capped (2 normally, 3 if slower than 3× the MTM time), so the rules group is adapted with realistic times. Shadow LLM answers that arrive after the session ended are still logged. |
| `v2.2.1` | **Decider switch** for the rule-based vs. LLM-based study (participant / rules / llm, automatic one-level-up changes on a fixed ladder, §6a). Fixes: USB buzzer works after clicks in the Workspace, reviews after the session are saved, tracker loss no longer counts as 0 % gaze share, closing during an LLM call keeps its answer, cooldown = 2 repetitions. Gemini removed from the menus. |
| `v2.2` | No calibration screen and no trial run: a requested change is applied right away with a change notice. Shadow advice (rule engine vs. LLM, logged only). NASA-TLX and usage questionnaires. Study export. Tools for the earlier study and for LLM dry runs. Local LLM **qwen3.5:9b** via Ollama for both the layout calls and the step checker (see §1). |
| `v2.1.0` | First release: participant window, Workspace, GP3 client, camera check, gamification. |

## 1. Setup from source (Windows)

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m app.main --check      # checks config, content, media, references, rules and survey
```

### LLMs

The app makes two kinds of LLM call:
- **Decision:** none / merge / repair / down after every repetition (§6a).
- **Step checker:** comparing each camera photo with the step's reference image.

Both are chosen in Workspace → Live → pre-flight.

| Option | Needs | Notes |
|---|---|---|
| `mock` | nothing | Deterministic stand-in for tests. It decides like the rule engine. For photos it compares pixels (an 8×8 block comparison) and does not understand the assembly. |
| `ollama` | [Ollama](https://ollama.com) running locally | No API key, and the data stays on the lab PC. Default for both calls: **`qwen3.5:9b`** (`llm.ollama.model` and `verification.ollama_model`). See *Local LLM with Ollama* below. |

### Local LLM with Ollama (qwen3.5:9b)

1. Install or update [Ollama](https://ollama.com/download). Qwen 3.5 needs a newer Ollama than 0.21; it was tested with 0.40.
2. `ollama pull qwen3.5:9b` (about 6.6 GB).
3. Keep Ollama running (the Ollama app in the system tray, or `ollama serve`).
4. In the pre-flight choose `ollama` for the LLM and for the step checker.
5. Check it on a recording: `.venv\Scripts\python -m tools.llm_dryrun --latest --llm ollama` (see §6c).

Settings in `config.yaml` → `llm.ollama`:

| Setting | Value | Why |
|---|---|---|
| `num_ctx` | `16384` | Context window. The model's default (64k) needs 8.7 GB and does not fit an 8 GB GPU; calls then run partly on the CPU and time out. With 16k the calls take 3-19 s. Use `null` for the model default on a bigger GPU. |
| `think` | `false` | Qwen 3.5 is a thinking model; without this, answers are slower and often not clean JSON. |
| `timeout_s` | `40` | One decision call. A failed or refused answer is asked once more (`llm.advice_max_retries`). |
| `load_timeout_s` | `180` | Test call when the session is started: loads the model while the participant fills in the form. In the LLM group the session does not start without it. |
| `keep_alive` | `60m` | The model stays loaded between repetitions. |
| `num_predict` | `600` | Longest answer (stops endless answers). |
| `temperature` | `0` | Same input, same answer: the LLM group's decisions are reproducible (checked: 3 identical answers in a row). At 0.2 the same data led to a level change after repetition 5 in one trial and after repetition 4 in the next. Also used by the step checker. |

Tested on an RTX 4060 Laptop GPU (8 GB) with `qwen3.5:9b`:

| Call | Result | Time per call |
|---|---|---|
| Decision | see §6g | about 5 s |
| Step checker | 12 of 12 right on the sample set's reference images | 2-3 s |

The step checker has not been tested on real webcam photos yet (see §11).

**Other vision models for the step checker:**
`qwen2.5vl:7b` (about 8 GB GPU memory), `qwen2.5vl:3b` on weaker PCs, `gemma3:4b`, `gemma3:12b`, `llama3.2-vision`.

The Workspace shows how often the model agreed with the observer (see §5), so you can compare models on real data.

## 2. Running a session

```powershell
.venv\Scripts\python -m app.main             # participant window fullscreen on screen.monitor_index
.venv\Scripts\python -m app.main --windowed  # participant window in a normal window (testing)
```

1. **Workspace → Live → pre-flight:** choose the following, then press **Start session** (enabled once gaze samples arrive):
   - the decider (study group: `rules` or `llm`) and the gaze source
   - the LLM
   - the **camera**: `usb` with a device, `mock` or `off`
   - the **step checker**: `ollama`, `mock` or `off`
   - gamification on or off at the start

   The eye tracker is calibrated in **Gazepoint Control** before the session; the app has no calibration of its own.
2. **Intake:** the participant enters:
   - a 7-character ID (A–Z and 0–9)
   - age, typed as a number
   - the questionnaire answers
   - the item to build, if more than one set exists

   An ID that already has a session folder is rejected.
3. **Player:** "Next" is a mouse click or the `input.next_key` key (a USB buzzer mapped to Space works; `Enter` means both Enter keys). The key reaches the player even after you clicked in the Workspace, and it never presses a Workspace button; only a Workspace text field you are typing in keeps it. After every "Next", the board is photographed and checked **in the background**, so the participant never waits (see §5).
4. **"Repetition N completed!" → "Checking your progress":** the decider answers. The participant waits at least `loop.analysing_min_display_s` and at most `llm.decision_timeout_s`.
5. If the instructions change, the **change notice** says what is different; **Continue** starts the next repetition. Otherwise the next repetition starts by itself with the same version.
6. **End session** shows the final questionnaires (NASA-TLX, SUS), then "Session complete". **Ctrl+Shift+Q** in the participant window ends the session immediately, without the questionnaires.

Every run is a regular repetition, so `run` and `repetition` are equal.

## 3. The Workspace

| Section | Contents |
|---|---|
| **Live** | **Session container:** pre-flight settings and hardware telemetry (tracker, sample rate, camera) with **Start session**; while a session runs these collapse to the live **tracker** status, the session summary and **End session**. **Live verification container** (one job: is the step done right?): the **stimulus mirror** (AOIs, current step, live point of regard), the **camera check** (reference image and board photo side by side, verdict with confidence, Correct / Error to confirm or correct it, **Needs review** queue) and **observer verification** (Ctrl+1 / Ctrl+2). Beside it: the last decision with its reason, and in red the latest **problem** (LLM not ready or failed, files not writable). The header only shows state, participant, run and the number of checks to review. |
| **Recordings** | Every stored session, newest first, with a thumbnail of its last board photo, the time spent assembling, the date, condition, runs and status. You can filter the list, see the details of a selected session, and use **Open in Visualizations**, Show in folder, **Export package** and **Delete recording** (removes the folder with everything in it after a confirmation; the running session cannot be deleted). |
| **Enrichments** | **Instruction sets** (steps, text, MTM time, media, reference image); **Media library** (files plus a one-sentence description for the LLM); **Reference images** (one photo per step of the correct board after that step, imported or taken with the camera using the live preview). Everything is validated and saved as JSON. |
| **Visualizations** | Shows the live session or any recording. **Runs**: step time vs. MTM, AOI dwell and the metrics table. **Analytics**: time across runs, **errors per run**, steps with errors, intake answers and SUS score. **Camera checks**: every check with photo vs. reference, and how often the model agreed with the observer. **LLM calls**: the full prompt and raw output. **Decisions & versions**. |
| **Downloads** | Every file the app produces, by session (logs, summaries, photos, versions, exports) plus app files (config, instruction sets, media library, rules, prompts, logs, AOI layouts). You can open a file, show it in its folder, save a copy, or **export the AOI layout** as JSON and PNG. Session packages are exported in Recordings. |

## 4. Gamification (on / off in the pre-flight)

The chips have their own **gamification AOI** (top right). It stays in place as blank space when gamification is off, so the gaze data stays comparable. The progress AOI holds only "Step X of N" and the step track.

| Element | Where | Behaviour |
|---|---|---|
| **Guide** | text AOI | A builder with a Duplo-yellow hard hat who *says* each step; the text sits in a cloud bubble with "STEP n" above it. The mouth moves for `speak_s` after a new step, then smiles. The eyes blink. |
| **Repetition** | gamification AOI | "Repetition N" |
| **Streak** | gamification AOI | Counts steps verified correct in a row, by the observer or the camera (or repetitions without "Back", depending on `streak_mode`). It flashes when it grows. |
| **Points** | gamification AOI | `points_per_step` once per step, plus `points_correct_bonus` when a step is verified correct. Going Back and pressing Next again doesn't earn the points twice. |
| **Level** | gamification AOI | Level 0 Base, 1 Compact, 2 Pro (follows the merge level). Unlocking a level is shown on the change notice. |
| **Cheers** | small tag on the cloud bubble | Only at the `cheer_streaks` milestones (3, 5, 10), shown for `cheer_s` seconds |
| **Run results** | "Repetition completed" screen | New personal best, steps verified correct, points earned in this run |

All values are in `config.yaml` → `gamification`.

## 5. Camera check (automatic error verification)

1. After every "Next", the board is photographed (`camera.settle_ms` later, so the hand is out of the way). The photo is saved as `photos/run001_step03_0003.jpg`.
2. A background worker sends the step's **reference image** and the photo to the step checker, together with the step text, part, quantity and positions. The prompt is in `data/prompts/verification.txt`.
3. The answer must be strict JSON: `verdict` (correct / error / unclear), `confidence` (0–1, shown as %) and a short `reason`.
4. When the confidence is at least `verification.threshold` (default **80 %**), the verdict is applied automatically. It updates the step metrics, the streak and the points, and it updates the run summary even if the run has already ended.
5. When the confidence is lower, the photo is unclear, there is no reference image, the checker is off or the call failed, the step goes to **Needs review**. The observer decides with Correct / Error in Live or in Visualizations → Camera checks.
6. **Priority:** an observer review beats the live observer button, which beats an automatic camera verdict. Each step ends up with exactly one final verdict.
7. Every check is logged. A review is written again with `reviewed` set, so you can report the model's accuracy against the observer.

**Pick-only steps** do not change the board: the brick is in the participant's hand. The prompt tells the checker to compare the board with the reference and not to look for the picked brick (without this rule qwen3.5 marked 3 of 4 pick steps as errors).

Reference images are made in **Enrichments → Reference images**: take a photo per step with the study camera in its study position, or import one. A combined step uses the reference of its last base step. `python -m tools.make_placeholders` creates drawn placeholder references for the sample set.

## 6. Testing without hardware

- **Click-through:** gaze `mouse`, LLM `mock`, camera `mock`, checker `mock`, and `--windowed`. The mock camera "photographs" the reference image; `camera.mock_error_every_n` simulates assembly errors.
- **Fake tracker:** gaze `mock` starts a fake GP3 TCP server on port 4343. To run it on its own: `.venv\Scripts\python -m app.gaze.mock_server --port 4343 --rate 60`.
- **Automated tests** (headless, no hardware, no network): `.venv\Scripts\python -m pytest -q`. Last run: **216 passed**. They cover the full loop, intake, both deciders, error repair, camera check, Workspace pages, gamification, export, the earlier-study tools and break tests (path traversal, hostile file names, corrupt files, HTML injection).
- **Failure tests** (`tests/test_failures.py`, `tests/test_ollama.py`): LLM crash, wrong or forbidden answers, endless waiting, full disk, broken rule file, lost tracker, late errors, slow camera checks, and random sessions with all of this mixed.
- **Simulated participants** use the whole app with the real LLM: §6g.

## 6a. Rule-based vs. LLM-based adaptation

### The study switch: Decider

**Workspace → Live → pre-flight → Decider (study group)** sets, per participant, who changes the instructions:

| Decider | What happens after each repetition |
|---|---|
| `rules` | The **rule engine** decides whether to change the level (up, repair, down, see below); the change is applied automatically with a short notice. |
| `llm` | The same, but the **LLM** decides (prompt `data/prompts/advice.txt`, local qwen3.5:9b). |

- **Same instructions in both groups:** the levels come from a fixed ladder (`app/loop/ladder.py`). For tasks A and B they are pre-made from the supervisor's files (`data/ladders/<set id>.json`, §6f): level 0 = pick and place as separate steps (24), level 1 = pick and place in one step (12), level 2 = one step per layer (3). A set without a ladder file gets a ladder built in code (level 1 = pick + place combined, level 2 = identical parts combined). No LLM writes text, so the two groups differ only in *when* and *in which direction* the level changes.
- **Possible changes** (the same for both deciders; the deciders cannot hide content):

| Action | What the participant gets | Offered when |
|---|---|---|
| `none` | the same version again | always |
| `merge` | the next level up; in a repaired version: the full level again (the detailed steps are combined again) | after an error-free repetition, at least `min_runs_before_up` (2) repetitions on the current version, not at the top level; after a `down` only after 4 error-free repetitions in a row |
| `repair` | **only the steps with errors** are shown one level more detailed (e.g. level-1 step 3 → its pick step and its place step); all other steps stay | after errors in **2 repetitions in a row** on the current version |
| `down` | the whole level one step more detailed | after repeated errors, or errors in a repaired version |

- **Error repair, step by step:** errors in a repetition (any steps) → **one more chance** (`none`; nothing else is offered). Errors again in the next repetition (any steps, also different ones) → `repair` of all steps that went wrong in these two repetitions. Errors again in the repaired version → `down` (whole level). Two error-free repetitions in the repaired version → `merge` back to the full level. An error is a step verdict "error" from the observer, a confident camera check or a review; errors are stored per base step, so they keep their meaning when the level changes. Which steps a repair splits is computed in code from these errors (`app/advice/levels.py`); the decider only chooses the action, so the same errors give the same repaired version in both groups.
- **Safety limit for both deciders:** nobody moves up before 2 repetitions on the current version (after one there is nothing to compare). After a `down`, the next move up also needs `repair.clean_runs_after_down` (4) error-free repetitions in a row, because the more compact level was too hard before. Error-based changes (repair, down) do not wait.
- **Same screens in both groups:** after a repetition both groups see "Checking your progress" for at least `loop.analysing_min_display_s` (8 s), so waiting time does not differ between the groups. In the simulation 99 of 100 LLM answers were there within 8 s (median 6 s); a slower answer still makes the participant wait longer. Check this on the study PC.
- **Checked LLM answers:** the model first copies the facts (time, gaze, errors), then gives the reason, then the action. An answer with a wrong fact or an action that is not offered is refused and asked once more with the mistakes listed. Still wrong, failed or too late (`llm.decision_timeout_s`): the version stays, the error is logged and shown in the Workspace.
- **Late errors:** the decision waits for camera checks still running (`verification.decision_wait_s`). An error reported on the "completed" or waiting screen makes both engines decide again on the new data.
- **The other engine still runs in the background** (shadow advice below), so for every participant you also know what the other decider would have done.
- **Logged:** `session.json` → `decider`; `decisions.jsonl` → `auto_change` / `auto_keep` with decider, action, confidence and reason. The study export has a `decider` column, groups the Summary sheet by it and marks applied decisions as `source = decider_rules` / `decider_llm`.
- **Assign participants to groups in advance** (a written list, balanced over the instruction sets), and set the Decider before every session; the Workspace header shows it while the session runs.

### Shadow advice

After **every** repetition two deciders answer the same question - *should the instructions be adapted now, and how?* - from the **same features** and in the **same answer format** (`adapt_now`, `action`: none / merge / repair / down, `confidence`, `reason`):

| Decider | How it decides | Where to edit |
|---|---|---|
| **Rule engine** | explicit thresholds. On the ladder: errors as in the table above (`repair`: `error_runs_needed` 2, `window_runs` 2, `clean_runs_to_remerge` 2, `clean_runs_after_down` 4); up: no errors, time stable (±10 %) for 2 repetitions (3 if slower than 3× the MTM time; never more) **and** gaze settled: the share on text + image + video changed by at most `gaze_tolerance_pts` (9) points since the last repetition. If fewer than `gaze_min_valid_pct` (30 %) of the samples are valid, gaze is ignored and the reason says so. | `data/rules/rule_engine.json` (DRAFT) |
| **LLM** | guidance for the same situations, with exactly the same data as the rule engine (the earlier study's learning curve is no longer sent: the model quoted its numbers as the participant's). The app computes `error_situation` (first_errors_on_this_version / errors_repeated / errors_in_repaired_version / ...), the repair candidates and a per-step table of the last 3 repetitions (error steps, Back steps, step times), so the model does not have to count | `data/prompts/advice.txt` |

The answer of the study group's decider is applied; the other one is **only logged** (`advice.jsonl`, LLM prompt and raw answer in `llm_calls.jsonl`). The features are computed in code (time change vs. the previous repetition, stable flags, shares, MTM ratio, errors), so the LLM never has to do arithmetic. Gaze shares only use steps that have gaze samples; a repetition without any gaze sample has no shares (not 0 %), so tracker loss never looks like "never looked at the video". Analytics shows when each first proposed a change; the Study export has all of them. Switch with `advice.rules` / `advice.llm` in `config.yaml`.

## 6b. Using the earlier study

```powershell
.venv\Scripts\python -m tools.prior_study summarize ..\Results_Combined.xlsx     # -> data/reference/prior_study.json
.venv\Scripts\python -m tools.prior_study replay ..\Results_Combined.xlsx       # rules on all participants
.venv\Scripts\python -m tools.prior_study replay ..\Results_Combined.xlsx --llm ollama --group BUB --max-participants 3
```

- `summarize` stores only **aggregates** (median / mean / SD per group and repetition; no rows, no initials). It drops the duplicated participant and reads the back-button frames correctly (their headers are mislabelled in the workbook).
- `replay` runs the rule engine (and optionally the LLM) repetition by repetition over every participant and writes `exports/prior_replay_<stamp>/` (`replay_decisions.csv`, `first_adaptation.csv`, agreement rules vs. LLM). Use it to tune `rule_engine.json` before the study. The old study used a different task (FischerTechnik, 26 steps) and had no adaptation, MTM times or error data.

## 6c. Testing a real LLM without a participant

```powershell
.venv\Scripts\python -m tools.llm_dryrun --latest --llm ollama     # or a session folder
```

For every repetition of a recording it sends the decision call exactly as in the session and prints validity, action, the rule engine's action, reason and response time; the report goes to `exports/llm_dryrun_<stamp>.json`.

- Only step times, gaze shares and errors are sent - never the participant ID or questionnaire answers.

## 6d. Study export (for the analysis)

Workspace → Recordings → **Study export (all recordings)**, or `.venv\Scripts\python -m tools.study_export`. Writes `exports/study_<stamp>/study_<stamp>.xlsx` plus one CSV per sheet:

| Sheet | Content |
|---|---|
| README | what every sheet and column means |
| Participants | one row per recording (like the earlier study's main table): `Time_<r>`, `Rel_<r>`, `Share_<aoi>_<r>`, `Instr_no_buttons_<r>`, errors, back presses, step times `D<r>_<s>`, questionnaire scores and items, first adaptation per source |
| Steps | one row per recording × repetition × step: dwell per AOI, transitions, revisits, errors |
| Runs | one row per recording × repetition, including version, level, MTM ratio and the **level path**: `split_steps` (steps shown in detail after a repair), `error_steps`, `decision` / `decision_action` (what the decider did after the repetition) |
| Adaptations | applied changes and every answer of both engines |
| Summary | mean / SD / median per condition and repetition |
| Data quality | completeness, valid gaze share, invalid LLM answers, duplicate recordings, repeated IDs |

Everything is computed from the raw logs, so re-exporting after excluding a recording reproduces all numbers. Shares are time-based (gaze samples weighted by step duration), not frame counts.

## 6e. Questionnaires at the end

`post_survey.surveys` in `config.yaml` (shown in this order): **nasa_tlx** - workload, 6 items on 1-10 (the same range as the earlier study's workload items); **sus** - System Usability Scale, 10 items on 1-5, score 0-100. Both use **simple English wording** (e.g. "Time pressure" instead of "Temporal demand", "awkward" instead of "cumbersome", as in Bangor et al. 2008); the meaning, order and scoring of the items are unchanged. Report the wording in the thesis. The earlier *usage* questionnaire (which content was used per repetition) was removed in v2.3. All are JSON files in `data/surveys/` and are saved in `survey.json`.

## 6f. Study material (the supervisor's tasks A and B)

The supervisor's files are kept in `media/` (not used by the app directly): `Anleitung Studie Statisch.JSON` (task A) and `Anleitung Studie Adaptiv.JSON` (task B), each with three levels, plus `images/` and `videos/`.

- **Media** are imported into the media library under `data/media/study/` (`parts/` brick images, `task_a/` and `task_b/` board photos `Studie_*`, layer photos `Studie_*_Ebene_*` and videos `AV*` / `Bv*`; `unused/` the older videos `B1`-`B8` that no step uses).
- **Not in the public repo:** `media/` (the supervisor's source files) and `data/media/study/` are in `.gitignore` (the supervisor's material is not published). On a new PC, copy both folders from the lab copy into the app folder; the instruction sets and `catalog.json` already point to them. Without them `--check` fails with "media file missing" (on purpose; only the GitHub release build uses `--allow-missing-media`).
- **Instruction sets and levels** are made by `tools/supervisor_import.py`:

```powershell
.venv\Scripts\python -m tools.supervisor_import            # compare with the existing files
.venv\Scripts\python -m tools.supervisor_import --write    # write missing files (--overwrite: replace)
```

| App level | Supervisor | File | Steps | Media per step |
|---|---|---|---|---|
| 0 | Level 1 | `data/instruction_sets/duplo_task_a.json` / `_b` | 24: take brick, place brick | brick image; board photo + video |
| 1 | Level 2 | `data/ladders/duplo_task_a.json` / `_b` (`levels[0]`) | 12: take and place one brick | brick image + board photo |
| 2 | Level 3 | same file (`levels[1]`) | 3: one layer each | layer photo |

Texts are translated 1:1 to English; expected times are the supervisor's. The final "Fertig" step is left out (the app has its own end screen; its image is missing). Corrected errors of the source, each checked against the board photo: task B step 8 columns 5-6 (Level 1 said 3-4), task B step 10 columns 7-8 (typo "7-80"), task A step 9 green (Level 2 said yellow). The board photos are also the reference images of the camera check (the purple frame marks the new brick).

## 6g. Simulated participants

```powershell
.venv\Scripts\python -m tools.simulate_study --decider rules --no-shadow                  # fast, no LLM
.venv\Scripts\python -m tools.simulate_study --decider llm   --out exports\simulation\test  # needs Ollama
.venv\Scripts\python -m tools.simulate_study --decider rules --out exports\simulation\test  # adds the other group
```

Ten invented people (`data/simulation/personas.json`: average, fast and slow learners, many "Back" presses, error-prone, hard steps, lost tracker, irregular times) take part in **both** groups. They use the real windows: intake form, every step with gaze, observer verdicts, change notices, questionnaires, export. Only the clock is moved forward. The results are read back from the saved files and compared with what the person did. Output: `report.md` (per person, cumulative, every repetition) and `runs.csv`.

**This tests the app; it is not evidence for the thesis.** The people follow formulas shaped like the earlier study, and a formula cannot show which decider helps real participants more.

Last run (2026-12-26, qwen3.5:9b, 10 repetitions per person):

| | rules | llm |
|---|---|---|
| Sessions finished / data stored correctly | 10 / 10 | 10 / 10 |
| First move up after repetition (mean) | 5.4 (one person never) | 4.4 |
| Moved up before the task was learned | 0 | 3 |
| Errors | 30 | 39 |
| Mean final level | 1.3 | 1.6 |
| LLM answers valid | 100 / 100 (background) | 100 / 100 |
| LLM answer time, median / longest | 6.8 / 17.1 s | 6.0 / 11.1 s |
| Both engines chose the same action | 76 % | 84 % |

These numbers are from before the longer wait after a `down` and the 8 s waiting time were added. Only one of the ten people ever got a `down` (SIM0008); repeated on 2026-12-28 in both groups: after the `down` the person now stays on the detailed level, where the LLM moved up again after 2 repetitions before (levels `0 0 0 0 1! 1! 1*! 0 0 0`, 6 instead of 8 errors).

Run nothing else on the graphics card during a session: the model needs most of an 8 GB GPU (one out-of-memory error was seen while other programs used it; the retry answered).

## 7. Session output

Each session writes `sessions/<participant_id>_<YYYYmmdd_HHMMSS>/`:

| File | Content |
|---|---|
| `session.json`, `config.yaml` | participant, intake answers, settings; the config used |
| `gaze.jsonl` | every gaze sample |
| `events.jsonl` | step events and every state transition |
| `summaries.json` | one RunSummary per run (per-step metrics incl. verified errors) |
| `observations.jsonl` | every applied step verdict, with `source`: observer / camera / review |
| `verifications.jsonl` | every camera check: photo, reference, model, verdict, confidence, reason, review |
| `photos/` | board photos (one per step and run) |
| `llm_calls.jsonl` | every LLM call: full prompt, raw response, validation, latency |
| `decisions.jsonl`, `survey.json`, `versions/` | decisions (auto_change / auto_keep), questionnaires, instruction versions |
| `advice.jsonl` | both engines' answers after every repetition: features, rule engine decision, LLM decision |

Writes are atomic, and the loader tolerates damaged records and older session formats. **Export** writes CSVs (incl. `verifications.csv`) and `session_data.json`.

## 8. Customising (nothing is hard-coded)

| What | Where |
|---|---|
| All settings: AOIs, keys, ID pattern, intake, loop, gamification, camera, verification, LLMs, limits, logging | `config.yaml` (or the file in env `GAZE_APP_CONFIG`) |
| Every user-visible text | `data/locale/en.json` |
| Colours, fonts, chart palette, icons, window logos (`logos`: participant = eye, workspace = analysis; files in `data/icons/`, exe icon `packaging/app.ico`) | `data/theme.json` |
| Instruction sets, media library, reference images | Workspace → **Enrichments** (stored as JSON under `data/`) |
| Pre-made levels of an instruction set | `data/ladders/<set id>.json` (made with `tools/supervisor_import.py`, §6f) |
| Rule engine thresholds and the safety limit | `data/rules/rule_engine.json` |
| LLM prompt wording (decision and step check) | `data/prompts/*.txt` |
| End questionnaires (NASA-TLX, SUS) | `data/surveys/nasa_tlx.json`, `data/surveys/sus.json` |

## 9. Security and robustness

- **Paths:** every content and media path is relative and must resolve inside its folder. Imported files get safe names, an allowed type and a size limit.
- **Text:** text from files, the LLM or participants is never shown as HTML.
- **Limits:** reads are size-limited, and LLM responses and photos sent to the checker are capped and downscaled.
- **Local only:** the mock tracker and Ollama connect to local hosts only.
- **Background work:** LLM calls and camera checks run in background threads. At the end of a session, checks still running are waited for (up to `verification.drain_timeout_s`) before the log closes.
- **Sleep:** Windows is kept awake during a session. Closing the lid still puts a laptop to sleep: keep it open and plugged in. After waking up, a decision that took too long keeps the version and the session goes on.
- **Memory clean-up** runs only in the GUI thread (`app/core/gui_gc.py`); in a worker thread it could destroy old windows and crash the program.
- **Full disk / locked file:** a failed write is shown in the Workspace and does not stop the session.
- **No promise of 100 %:** every failure we know of ends safely (same version, logged, visible to the researcher). Unknown failures, a power cut or broken hardware are still possible.
- **Errors:** uncaught errors go to `logs/app.log` and a dialog instead of closing the app.

## 10. Packaging

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

The script runs the tests first. It then builds `dist\GazeAdaptiveStudy\GazeAdaptiveStudy.exe` and copies `config.yaml` and `data\` next to it, so they stay editable.

## 11. Before the study: things to verify

- **TODO-VERIFY (live GP3):** the Open Gaze API names in `config.yaml` were checked against the *Open Gaze API Ver. 2.0* PDF, but not yet against a real GP3.
- **Camera position:** mount the USB camera so it sees the whole board from above. Take the reference images from exactly that position, and check the photos in Live during a pilot run.
- **Step checker:** `qwen3.5:9b` was only tested on rendered reference images. Take a few real photos with the study camera (with hands, glare, slightly off angles) and run a pilot. Review its checks and look at the agreement shown in Visualizations → Camera checks. Adjust `verification.threshold` if needed.
- **Eye tracker:** calibrate in Gazepoint Control before every participant and select the participant's monitor there.
- **Rules and prompts:** the thresholds in `rule_engine.json` and the prompt are **DRAFT**: tuned on the earlier study and simulated people, not on real participants of this task. The model's reason text can quote numbers wrongly; levels and repaired steps always come from the app.
- **Full rehearsal:** run one complete session with the real GP3, camera, Ollama and buzzer on the lab PC. The simulated sessions (§6g) use no hardware.
- **Monitor:** set `screen.monitor_index` to the tracked monitor.

## Project structure

```
app/
  main.py, config.py, i18n.py, clock.py
  core/        files (safe paths, atomic writes, caches), gui_gc, repository (content JSON, media import)
  models/      pydantic models: instruction, gaze, metrics, LLM I/O, logs, content, verification
  camera/      board camera: USB webcam (Qt Multimedia), mock, off
  vision/      step checker: Ollama / mock clients, check job + validation, background queue
  ui/          participant: intake, player (speaking guide), saved, analysing,
               change notice, survey; Workspace: workspace, live_page, recordings_page,
               enrichments, visualizations_page (session_tabs, charts), downloads_page, mirror,
               setup_screen, workspace_widgets; style, icons (QtAwesome), theme
  gaze/        source interface, GP3 client, mouse source, mock server
  pipeline/    AOI mapping, logger, preprocessing, summaries, verdicts, archive (incl. delete), export,
               study export,
               AOI layout export
  llm/         client interface, factory, Ollama, mock, prompts, validation
  advice/      shadow advice: features, rule engine, LLM advice call, same data for both
  loop/        controller (session state machine), ladder (levels)
data/          instruction_sets/, media/ (+ catalog.json, references/), ladders/, rules/, prompts/, locale/, surveys/,
               simulation/ (assumptions about the simulated people)
packaging/     PyInstaller spec + build script
tests/         pytest suite
tools/         placeholder media generator, prior_study (summarize / replay), llm_dryrun, study_export,
               simulate_study, supervisor_import
```
