# Home studio: video, images, music and voices on the household's own card

Status: **first version** (2026-09-28): the manager, the Studio page and Alfred's
`studio` skill. The measurements below are from the prototype on this card.

## What it is

One service, `home-studio`, owns one GPU and nothing else touches that card.
Everything generative goes through it: a video from a storyboard, a picture,
a song with lyrics, a voice cloned from a sample. People reach it from the
portal (a Studio page, signed in as themselves) and from Alfred (a skill), and
both land in the same queue.

The engines are [WanGP](https://github.com/deepbeepmeep/Wan2GP) (Wan2GP), used
headless through its Python API -- **home-studio uses WanGP**, and says so in
its interface as WanGP's terms ask. One WanGP session runs inside the manager's
own process, so one process decides what is on the card at any moment.

| Job | Model (WanGP id) | Why this one |
|---|---|---|
| Video with sound | MiniMax H3 FL2VA, pruned 20B, int8 (`minimax_h3_fl2va_pruned`) | open weights, synchronized stereo audio, first/last frame, continuation |
| Video from references | MiniMax H3 Ref2VA (`minimax_h3_ref2va_pruned`) | characters and voices kept from reference clips |
| Picture, quick | FLUX 3 Klein 5.6B (`flux3_klein`) | under a minute; Spanish spelled right; good posters |
| Picture, high quality | MiniMax H3-Image, pruned 20B (`minimax_h3_image_pruned`) | the most real people and photographs; ~4 megapixels, 3-4 minutes |
| A page's background | Z-Image Turbo (`z_image`) | soft and sparse as asked, in ~25 s; FLUX 3 draws it too strong to read over, H3-Image as well but in 3-4 minutes |
| Song with vocals | ACE-Step 1.5 (`ace_step_v1_5_turbo_lm_1_7b`) | MIT, Spanish, up to 10 min, fits 12 GB |
| Instrumental / effects | Stable Audio 3 | licensed training data, up to 6 min |
| Voice clone (speech) | Qwen3 TTS base / IndexTTS2 | measured in Spanish in audio-cpp |
| Voice replacement (singing) | SeedVC | a sung track in a cloned voice |
| Lyrics, shot prompts | the household's assistant model | writing is not the card's job |

## The manager

- **One queue for the card**, persistent across restarts. Every job from every
  person is in it; each person sees their position, an estimate, and the
  other jobs ahead by owner and kind (never their prompts or content).
- **Fair order**: a long video is many shot-jobs, interleaved with other
  people's short ones, so one film does not hold a picture for an hour.
- **Model residency**: the model a job needs is loaded once and kept while
  jobs for it are next; a swap is minutes, so the queue groups by model
  where that does not starve anybody. Idle, it unloads everything.
- **Projects**, per person, on the big disk: a timeline of shots (prompt,
  duration, references, the take chosen and the takes kept), songs, images.
  Save, load, duplicate. A retake never deletes the previous take.
- **Long videos** are shots generated in order, each starting from the last
  frame of the one before, then stitched (ffmpeg, on the CPU).
- **Changing one part** re-generates that shot only, anchored to the last
  frame before it and the first frame after it, so both joins still match.
- **Assembly**: music or narration under a video, crossfades, final render.
- **Alfred** writes and polishes lyrics and shot prompts, and can submit and
  report on jobs through the same API.

## Reserving the card

The card is the Studio's whenever nobody has asked for it. Anything else that
needs it to itself -- the Programmer's local model, the coding benchmark, a
program of the household's own on the LAN -- **reserves** it
(`studio/gpu.py`) and waits its turn:

- **One holder at a time, first come first served.** The Studio's running job
  finishes first; no Studio job starts while any reservation holds or waits.
  Only the house's own tools (the Studio's secret with a parent's flag) may
  ask for the card *now*, which stops the job on it and queues it again; the
  card token may not.
- **Every reservation says roughly how long** (`minutes`, 1-720). It is an
  estimate, not a limit: the page and the ones waiting are told when the card
  should come back, running over is shown and never enforced, and a heartbeat
  may correct it.
- **A heartbeat every ten minutes; fifteen without one ends it.** Any request
  about a reservation counts. A holder that dies gives the card back on its
  own. Reservations are kept on disk (`queue/gpu-reservations.json`), so a
  Studio restart does not end one, and each gets a fresh fifteen minutes after
  it.
- **Granted only when the card is free**: the Studio's worker stopped and at
  most 1.5 GB in use. The Studio checks the same before every job, so a holder
  that lost its reservation but still has a model loaded is waited for, not
  run over. A waiting reservation says what it waits for (`waiting_for`):
  `reservation` (another is ahead), `studio` (its job finishes first) or
  `card`, with `card_busy_mb` -- memory held by something that never
  reserved the card, often the program asking. That one does not clear on
  its own: unload, then reserve, or let `card run` start the program after
  the grant.

Before this the card was lent with the parent's pause and a reason -- one
in-memory flag shared by every borrower, each checking the others by hand.
`/api/admin/pause` still exists for parents and for updates; borrowers no
longer use it.

### The API

On the Studio's port (`services.home-studio.port`, on the LAN at
`dns.studio`). Authenticate with either the Studio's secret headers or
`Authorization: Bearer <card token>`. The token reaches these routes and
nothing else: `./home-stack card --token` prints it (derived from
`PROXY_SHARED_SECRET`, `derive_studio_gpu_token`).

| | |
|---|---|
| `GET /api/gpu` | the card (`device`, the Studio's job and its `ends_in`) and every reservation: holder, purpose, state, `minutes`, `ends_in` / `starts_in` |
| `POST /api/gpu/reservations` | `{"holder", "minutes", "purpose"?, "wait"?}` → 201 with its `id`; `wait` (s, ≤60) answers as soon as it is granted |
| `GET /api/gpu/reservations/<id>?wait=55` | its state (`waiting_for` while it waits), and a heartbeat; `wait` as above |
| `POST /api/gpu/reservations/<id>/heartbeat` | `{"minutes"?}`: still here, and optionally how much longer from now |
| `DELETE /api/gpu/reservations/<id>` | give the card back |

A **lease** is the same request with `"card": false`: the same minutes,
heartbeat and fifteen-minute expiry, but no place in the line and no claim on
the card, so it never holds a Studio job back. Its answer -- and only that one
-- carries `studio_token` and `expires_with` (the lease's id). Sent as
`Authorization: Bearer <studio_token>`, it works as one fixed service login
(`service`, never a parent's) on that login's own projects, uploads, items,
jobs, files and the queue (`SERVICE_ROUTES` in `studio/app.py`), and nowhere
else; using it is a heartbeat, and it dies with the lease. That is how a
program queues pictures: a lease while its jobs are in the Studio's queue,
and a card reservation only after they are done -- never both, or it waits
for itself. Only the token's hash is kept on disk.

404 on a reservation means it ended -- released, expired, or ended by a
parent -- and the holder should stop using the card. The id is the only
handle on it; the list shows ids only to a parent's tool.

From this machine, `./home-stack card run -m 30 -n "Name" -- <command>` does
all of it: reserves, waits, runs the command with `CUDA_VISIBLE_DEVICES` set to
the card, sends the heartbeat, and releases when the command exits.
`./home-stack card` shows who has it.

## How the pieces fit

    phone / browser ── portal /studio (page) ── /studio/api/* ──┐
    Alfred ── skill `studio` ── portal /studio/api/* ───────────┤  login, name, parent?
                                                               ▼  + derived secret
                                    home-studio :<port>  (FastAPI, one process)
                                      ├─ store.py     the queue (SQLite), fair order, estimates
                                      ├─ projects.py  per-login projects on disk
                                      ├─ manager.py   one job at a time; continuity; filing
                                      ├─ media.py     ffmpeg: frames, stitch, mix (CPU)
                                      └─ worker.py    child process holding WanGP → GPU
                                               │
                                    done → portal /studio/api/notify → ntfy → phone

- The portal forwards `/studio/api/*` with `X-Studio-User` (the login),
  `X-Studio-Name` and `X-Studio-Admin`, and the secret `derive_studio_secret()`
  makes from `PROXY_SHARED_SECRET` -- nothing to type, nothing to rotate.
- The studio's API is published on the LAN port but refuses anything without
  the secret; nothing outside the house reaches it.
- **WanGP runs in a child process.** Its API keeps the last model loaded and
  has no call to give the card back, so the manager stops the worker after
  `idle_s` (default 10 minutes) with nothing to do. A crash in a model takes
  the worker, not the queue or the page.
- The worker reports over its own pipe: WanGP's API captures stdout while a
  job runs, so nothing printed there can be a report.

## Things learnt building it

- **One cuBLAS.** A `nvidia/cuda` base image plus PyTorch's cu130 wheels put two
  `libcublasLt` versions in one process, and the first matrix multiply failed
  with `CUBLAS_STATUS_INVALID_VALUE`. The image is plain Ubuntu; the wheels
  bring CUDA, the NVIDIA runtime brings the driver.
- **Triton INT8, not Comfy Kitchen.** WanGP's default INT8 kernels refuse
  ACE-Step's layer shapes on an RTX 3060 ("dimensions multiple of 4");
  `int8_kernels: triton` (in `wgp_config.json`) runs it.
- **SDPA attention and profile 5** for H3 on 12 GB, as the WanGP research found.
  Songs, instrumentals and voices ask for **profile 3.5** per job
  (`AUDIO_PROFILE`, `override_profile`): WanGP applies the command line's
  profile to every output, and under 5 a song streamed ACE-Step's weights from
  RAM for every token its LM decoded -- 2-3 GB/s over PCIe, the card 30% busy.
  The same 270 s song took 28.8 minutes under 5 and 6.2 under 3.5. Its LM still
  decodes on the `legacy` engine: `vllm` would need FlashAttention 2.
- **The GGUF Q2_K text encoder** (`config: gguf_q2_k`): 8.5 GB of RAM instead
  of ~65 GB for BF16.

## An audio story

The `audio_story` kind: no shots, only its audio items in order, its cast, and
one picture -- the cover, the image item `settings.cover` names. The page draws
the cover from what the person says it shows plus the project's look (a square
`image` job); the projects list shows it as the card's cover (`_cover`).

A voice line can be said by one of the cast (`speaker`, a character id): the
generate route resolves it to `voice_char`, and the manager clones that
character's own sample when the job runs. A character with no sample is
refused at generate, by name.

`POST /api/projects/{pid}/story` puts it together on the CPU, beside the queue,
under the same one-render-per-project state as the film. `story.plan` decides
everything and touches no file: voices and songs play whole one after another
(0.6 s apart); an instrumental followed by a voice before the next music is a
bed -- 2 s alone, then under those voices at 0.22, looped if short, faded out
into the next music or 2.5 s after the last voice; one followed by none plays
whole as an interlude; a song ends the bed under it. `media.story_mix` plays
the plan through one ffmpeg graph and levels it to -16 LUFS (spoken-word
apps' target); the result is an M4A with the cover embedded as its artwork, or
(`format: "video"`, which needs the cover) a square 1080 MP4 of the cover over
the sound at two frames a second. Renders carry `story: true`.

## A short film

The `short_film` kind is a music video's pipeline -- storyboard, shots,
cast, the film -- without the song, and with a script in front: its tabs are
Script, Storyboard, Video, Characters, Music & voices, Pictures and Files, and
a film with no shots opens on the Script.

`POST /studio/api/film-script` (the portal) asks the Designer for `{"title",
"characters": [{"name", "look", "personality"}], "scenes": [{"heading",
"shots": [{"prompt", "dialogue", "cast", "seconds", "continues"}]}]}` from the
idea, at about one shot per 7 seconds. A shot is clamped to 5-10 s (H3 runs
~5 card-minutes a second of video), a scene's first shot never continues the
one before, and a shot without a description is dropped. With
`new_characters`, up to three characters the story brings are made in the
project (one already there by that name is not); the cast is mapped back to
ids by name without case or accents. Shots are filed after a title card, the
scene's heading as the first shot's `title`; `replace` takes the old shots out
first.

Dialogue is one line per speaker, "Name: words". `recipes.h3_prompt` gives each
name of the shot's cast its own H3 speaker -- S1 for the first to speak, S2 for
the next -- and leaves the name out of what is said; a line whose "Name" is
not in the shot's cast ("Look: the sea") is an ordinary line, S1's, as every
line was before. The Script tab shows the scenes and shots as a script, the
description and the dialogue editable, and the card time the video will take
(`video_rate` from the queue).

## An explainer

The `explainer` kind is its points: shots that are a title card (`card`) or a
picture -- the storyboard's frame, or a clip made from it on the Video tab --
each with its narration, the voice card whose `point` is that shot, said by the
project's narrator (`settings.narrator`, a character with a voice sample). Its
tabs are Points, Video, Music & voices (its music only: the narrations are on
the points), Characters, Pictures and Files; the progress strip is off, since
the film it counts is not the explainer's.

`POST /studio/api/explainer-script` (the portal) has the house's own model write
it -- the Studio's vision model (`assistant.models.vision`), or
`STUDIO_WRITER_URL`/`_MODEL` -- not the person's assistant: a worksheet a child
hands it stays in the house. It takes a topic, a PDF or a photo (`source`, a
form -- a photo of the board is read like one page), or both, and asks for `{"title", "subtitle", "points": [{"narration", "picture" |
"writing"}]}` at about 35 words a point and ~140 a minute. A PDF of up to eight
pages is drawn page by page (pypdfium2) and read by the same model -- a text
layer turns a fraction into three lines -- and a longer one from its text; with
a PDF the writer is told to work through its exercises. Reasoning is off, as for
every call this model gets here: letting it reason over the script took 239 s
on a worksheet, padded every narration and dropped an exercise.

`look` decides how a point is shown. `pictures`: a picture, described in
English with no text in it and no style words (`STUDIO_STYLE_RULE`; the look
carries the style). `writing`: lines written by hand on a page, each asked for
as `{"words", "formula"}` and joined here as `words $formula$` -- asked to put
`$...$` round its own formulas, the 9B model forgot about one run in two.
`mixed`: the writer picks, per point. Written points also carry `exercise` (0
for an introduction or summary): an exercise is worked on one sheet, its
statement first and then a step a point, and each point is filed with
`continuity` off where the exercise changes -- an introduction or summary
shares the sheet of the exercise beside it. A label that repeats the formula
is dropped -- one run copied every formula into it. The points are filed as shots (a title
card first when asked; a written point is a shot with `write` and no prompt,
so nothing draws it), then one narration a point linked by id, under Alfred's
name. `replace` drops the old points and their narrations; the music stays.
With `auto`, the Studio is then told to make the rest (below).

The model is a 9B one, and **its working is not always right**: on a worksheet
of inverse functions each run slipped a sign or a step in one exercise of five.
The points are editable on the page before (or after) the video is made.

### Several files, one video each

`POST /studio/api/explainer-batch` (a form, the files as `sources`, up to 10)
makes every file its own explainer project, named after the file, with the
current project's language and look and the box's narrator and choices; the
current project takes the first file when it has no points yet. A narrator
that lived only in the current project is widened to all the person's
projects first, so each new one has it. The files are then written and made by
themselves one after another, in the portal's background (`_explainer_batch`):
one turn of the house's model at a time, not ten at once. A file that cannot be
read or written is told about with its name and the rest go on; one that is
made is told about by the Studio when its video is ready. The writing itself is
`_explainer_write`, the same code the single route runs.

### A written point

`write` on a shot (`clean_write`: up to 8 lines, 140 characters each) is drawn
on the CPU when the explainer is put together (`studio/handwriting.py`): a ruled
sheet on a desk, seen by the person writing, the lines appearing left to right
under a pen over the narration's length -- about 3 s for a full line, faster
when the point is short. A written point carries on the sheet of the written
point before it, those lines there from its first frame (`already`), and a new
sheet starts where its `continuity` is off, after anything that is not writing,
or when the sheet's eight lines are full: without that, every step of an
exercise was a fresh page and an exercise played as a row of short clips. Words are in Comic Neue (`fonts-comic-neue`, in the
Dockerfile; Humor Sans, matplotlib's xkcd hand, has no accents and no lower
case), formulas in Matplotlib's mathtext between `$...$` -- no TeX in the image.
What mathtext spells differently (`\text`, `\dfrac`) is swapped, notation left
among the words (`Dom f^{-1}`) is taken as a formula, and a line mathtext still
cannot read is written as plain text, never dropped. 12 s of 1080p takes about
8 s.

### Made by itself

`POST /api/projects/{pid}/explainer/auto` queues a frame for every point with a
picture to draw and none yet -- not sent for the assistant's review -- and every
narration not said yet, and remembers the run in `explainer-auto.json` beside
the queue (so a restart in the middle still ends in a film). After each of the
project's jobs (`_auto_step`, from the notify hook): a failure ends the run and
tells the person which piece; the last one in puts the explainer together and
tells them it is ready. Nothing missing, it is put together at once. The page's
one button, **🎬 Make the video**, is this call: a separate "put it together"
assembled what was there, and with the narrations not yet said that was a
silent run of points flashing by, a few seconds each.

`POST /api/projects/{pid}/explainer` puts it together on the CPU, beside the
queue: each point on screen for 0.4 s + its narration + 0.8 s (3 s at least; a
point with no narration yet holds for its own length), a title card for its
seconds, a written point as its page; a clip shorter than its narration is
followed by its last frame held. The narrations, and the first instrumental not
linked to a point at 0.15 under it all, are one soundtrack (`story_mix`,
levelled), laid under the stitched pictures without their own sound. H.264 at
1080p unless asked otherwise; with nothing drawn to take a shape from, the
pages are drawn at that size. Removing a point on the page takes its narration
with it.

## A podcast

The `podcast` kind is an audio story whose words Alfred writes: the same tabs,
cover, voice cards and assembly (`story.plan`, `POST /story`), with an episode
writer on top. `POST /studio/api/podcast-script` (the portal) takes a topic, a
length in minutes and the hosts -- characters with a voice sample, one to
three -- and asks the person's own assistant for `{"title", "lines":
[{"speaker", "text"}]}` at ~140 words a minute; a line by anyone but a host,
or empty, is dropped (names matched without case or accents), an unreadable
answer is asked for once more, and the lines are filed through the Studio's
`/items` as voice cards with `speaker` set, under Alfred's name, each given the
seconds its words take with room (5-120). With `music`, an intro and an outro
instrumental frame it with `alone: true`: an instrumental so marked plays whole
on its own when the episode is put together, instead of under the voices after
it. `replace` keeps only the episode's songs before filing the new script. The
page names an untitled project after the episode, shows each line as a compact
card headed by its host, and **Make every line** queues every card not made.

## Collections

A person's projects gathered under names they choose; a project can be in
several, or in none. They live in `<owner>/.collections.json` beside the
projects -- `{"collections": [{id, name, created}], "of": {project: [collections]}}`
-- and not in each `project.json`: where somebody files a project is not a
change to it, so it stays out of the project's history, and a revision brought
back never moves a project between collections. Entries naming a deleted
project or collection are dropped on read. A copy of a project joins its
original's collections; deleting a collection keeps its projects.

The projects page shows the collections and the projects in none; a collection
shows its own, and a project made inside it is filed there. The routes are
`POST/PUT/DELETE /api/collections[/{id}]` and `POST
/api/collections/{id}/projects` / `DELETE .../projects/{pid}`;
`GET /api/projects` carries each project's `collections` and each collection's
`count`, and `GET /api/projects/{pid}` its `in_collections` by name.

## Kinds of project

A project says what it is for (`kind`: music video, short film, explainer,
podcast, recording, free). The kind decides the page's starting shape and the
flow Alfred plans it with; every tool stays available in every kind. Only the
music video and free have a flow today -- the others are listed as coming.

## Storyboard

A frame per shot before any video: a picture on the image model, about a
minute, where the shot is ~25 minutes. `POST /api/projects/<p>/storyboard`
queues one for every shot without one (or the shots named, to redraw), drawn
with the project's look (`settings.look`, what the person said it should look
like) ahead of the shot's description, at the image size nearest the video's
shape (`recipes.BOARD_SIZE`). Frames are kept per shot (`boards`, the chosen
one `board`), apart from its takes. A shot that starts fresh -- the first, or
one that does not carry on from the one before -- starts from its chosen frame
(`start_board`), so what was approved is where the video begins; a shot that
carries on starts from the last frame of the one before, and its frame is only
for looking at. Until a shot is made, the page and the preview download show
its frame in its place: an animatic, timed to the song. The music video's
planner draws the storyboard first unless asked to go straight to video.

The **Storyboard tab** is where the frames are worked on: each shot's frame,
its time on the song and the words sung in it, its description (the same text
the Video tab edits -- there is one description per shot, not two), redraw,
and 📌 to make any picture already in the project its frame (a reference, a
generated image, another shot's frame; copied into the shot's folder,
`board_from`). A frame keeps the description it was drawn from
(`boards[].prompt`, the job's `shot_prompt`), so a shot described differently
since is marked, and "redraw the changed ones" redraws exactly those. The tab
makes no video. The **Video tab** reads the storyboard instead, by a switch at
its top that is on unless turned off (`settings.use_storyboard`): on, a shot
that starts fresh shows its frame as the picture it starts from, in place of
its own start-picture choice, and `generate` sends it as `start_board`; off,
the frames are not used. A video remembers the frame it started from
(`takes[].board`), so a video made before its frame was drawn -- or from
another frame -- says so, and Regenerate makes it from the frame.

### One correction for every shot

A note that is true of the whole storyboard -- "it is night in every shot",
"Mora always wears the red coat", "closer shots" -- is written once, in the box
under the tab's toolbar. The portal (`/studio/api/board-correct`) hands the
Designer (`assistant.models.designer`, the storyboard's writer) every shot's
description in order, the project's look, the characters and the note, in one
call, so the correction is applied the same way everywhere, and asks for exactly
as many descriptions back, a shot the note does not concern unchanged. The ones
that changed are saved under the assistant's name in the project's history --
one step to undo -- and redrawn, unless the box's "redraw" is unticked; a frame
left undrawn is marked changed like any edited shot. Recorded shots are not
descriptions and are left out.

### Drawn from pictures: the cast's own, and the film's style

A model given words only draws whoever the description makes them -- a
different face every frame, and a family's real people come out as strangers. A
frame or a portrait takes pictures as well whenever it has some to go on:

- **each cast member's chosen picture** -- their portrait, or the photo they
  were given -- up to three, so each looks like themselves;
- **the film's style pictures**: reference pictures flagged 🎨 in the Files
  tab, uploaded as such, or made one from any frame or image (🎨 beside 📌).
  Two at most; a third is refused rather than quietly left out.

The pictures are found when the job runs (`manager._refs`), and the prompt
says which is which: "image 1 is Bruma ... draw each of them as that picture
shows them, even when it is a photograph, in the style below; images 2 and 3
show the film's style: match their medium, rendering, line, palette and light,
not their content". One deleted since is left out and the numbering follows.
With no pictures at all, the frame is drawn from its words. H3-Image names its
references `<Picture 1>`; `recipes.picture_labels` turns "image 1" into that.

A shot can have **its own reference picture** (the picker on every shot): its
frame is drawn from it -- the place, the objects, the composition -- after the
cast's pictures and before the style ones, and the prompt says so.

The Designer writes the shots without seeing a picture: its model is hosted and
the pictures are the household's. So each reference picture is **put into
words** once by the house's vision model -- what it shows and its style -- and
kept on it (`description`); the plan, a correction and a redraw read those
words (`_studio_ref_words`).

A character's look can be **written from its picture** (✍️ on its card): the
house's own vision model (`assistant.models.vision`) describes what an
illustrator would need -- age, build, hair, face, clothes -- and nothing about
who they are; it is saved under the assistant's name. The picture never
leaves the house. A picture given to a character whose look is only a note -- under 80
characters, "Un bebe" -- starts that at once, in the background, and the
note's facts are kept.

### Style lives in the look, and only there

The project's look is put ahead of every frame's description and into every
shot's video prompt. So the descriptions carry no style of their own: two
places naming the style is two places that can disagree. Measured on a
household's music video (2026-10-01): its look said "realista", every shot
said "Disney style cartoon", and a correction had written "matching his
reference photo" into 29 of 34 shots. The image model never sees a photo;
it reads the word. The frames came out 2D, 3D and photographic by turns, and
redraws told to restate the look wrote "clean, realistic" into them.

- The Designer's redraws and corrections are told to name no style, repeat no
  look and mention no photo or reference picture (`STUDIO_STYLE_RULE`). A
  correction also takes such words out of descriptions that already have them.
- A correction about the style of the whole piece ("make it a 3D cartoon")
  changes the **look**, under the assistant's name, and every frame is redrawn.
  The Designer is asked to say 2D or 3D: "cartoon" alone is both.
- A frame is reviewed for style against the look and against up to two other
  frames, and only frames that passed **in the style** are used for that.
  Unreviewed frames used to stand in, and in a storyboard drawn in mixed
  styles the verdicts contradicted each other.
- A frame off-style scores at most 4 (6 if partly), whatever else it gets
  right.
- **One style unless a shot says otherwise.** A person may write a style into a
  shot's description on purpose (a black-and-white flashback, a child's
  drawing) -- the Designer never does. The step that turns the shot into a
  checklist also says whether its description asks for a style of its own
  (`own_style`); such a frame is held to that style instead of the look and the
  other frames, its review keeps it, and it is never another frame's style
  reference.
- 🔁 Refine leaves a frame that passed alone only when its review found it in
  the style (or in the style its shot asks for). One that passed before its
  style could be checked -- no look yet, no frame to hold it to -- is reviewed
  again, against the look and the frames that passed in it.

### Reviewing the frames

Every frame drawn is looked at when it lands -- a first drawing, a redraw,
the planner's, the assistant's (the Studio carries a review budget on each
frame's job and hands the filed frame to the portal's `/studio/api/frame-review`;
`review: false` on the request skips it). The looking is the house's own
vision model (`assistant.models.vision`, called directly on the endpoint the
deployer resolves for it; the pictures never leave the house), in two steps:
the shot is first made into a checklist of what a single still must show
(camera movement, sound and anything over time left out), then each item is
marked on the frame shown, partly or not, with rendering defects apart. The
score is counted from the marks -- the model does not choose it: asked to,
it listed a frame's real problems and still gave it 9/10.

Under 7, the Designer (`assistant.models.designer`, text only) writes the
prompt to draw it with instead. The card shows it in an editable box with one
action, "Use and redraw": it becomes the shot's description and the frame is
drawn from it, and the new frame is reviewed in turn -- description, frame and
video agree. 🔁 Refine runs that loop on every frame by itself, up to twice
each; the descriptions it rewrites are in the project's history under the
assistant, to undo. It starts with the frames already marked, redrawn at once
rather than looked at again: one whose description changed since it was drawn
(✏️), from that description, and one a review already scored under the bar,
from the description that review wrote. Then it reviews the frames with no
review yet. A frame reviewed at or over the bar and unchanged since is left
alone -- its review is of that very frame -- and so is one being drawn.
"Review all" still looks at every frame and redraws none.

### Cutting on the beat

A generated song keeps one tempo, and the beat tracker's beats wander around
it (0.395-0.557 s apart on a steady 0.492, a tenth of them more than 150 ms
off), so a song that keeps one tempo gets one: the tempo and phase whose
beats sit on the most onset strength, within 3 % of the tracker's
(`analysis.steady_grid`), less the onset envelope's one-hop latency. Section
changes snap to the bar line within half a beat. "Fit to the song" refits the
shots a project already has onto the song's bars and section changes -- each
keeps its place and its words -- and names the shots whose video is now
shorter than its new length.

## Characters

Who appears (`studio/characters.py`): a name, how they look (said the same
way in every storyboard frame and shot they are cast in -- the words are what
keep them recognisable), a personality (for the lines the assistant writes
them), pictures (uploaded, or a 🎨 portrait drawn from their look) and a
voice sample, recorded in the page or uploaded and kept as WAV, that their
lines are cloned from (▶ try it). A shot lists its cast; the music video's
planner is given the characters and names them on each shot.

A character starts in its project and its scope only widens, when the
person says so: this project -> all of mine -> the family's
(`<data>/projects/<login>/<project>/characters/`, `<login>/.characters/`,
`@family/characters/` -- `@` is never in a login). Widening moves the folder
and keeps the id, so projects that cast it keep finding it. Nothing narrows:
somebody else's film may be using a family character. Its creator and a parent
may edit or delete one; anyone may cast it. All of it is under the Studio's
data directory, in the same backups as the projects.

Not measured yet, and the reason a face can still drift between frames: an
image model that takes the character's picture as a reference (WanGP has
editing models that do), and replacing H3's own voice in a shot's dialogue
with the character's.

## Recording (the Recording kind)

🔴 in a Recording (or free) project: the screen, the camera or both, with the
microphone and -- from the screen -- the computer's sound. Made for tutorials:
show the screen, talk over it, and decide afterwards whether your face is in a
corner.

**Each source is a recording of its own.** With the screen and the camera both
on, the page runs up to three recorders at once: the screen with the
microphone (`main`), the camera (`cam`) and the computer's sound (`pc`, what the
browser's "Share audio" hands over). Nothing is drawn into or mixed with
anything else. Each sends its own pieces (`/recordings/<id>/chunk?n=&track=`),
and finishing tells the Studio when the camera and the computer sound started
relative to the screen (`cam_offset_ms`, `pc_offset_ms`), so each is encoded
lined up with the screen's clip and as long as it (`media.encode_camera`,
`media.encode_sound`) and kept on the take as `cam` and `pc`. A camera or
computer sound that fails to encode costs that track, not the recording.

**Decided afterwards, on the clip.** The camera's place is the clip's
`cam_layout` -- shown or hidden, a corner (`tl`, `tr`, `bl`, `br`), a share of the
width -- and the sounds' volumes are its `mix` (`mic`, `pc`, 0-200%). The page
lays the camera over the screen and plays the computer sound under it, each
following the screen's video (play, pause, seek, speed), so a change is seen
and heard at once; the recorder shows the camera where it will start out. The
film and the preview's download draw the camera in its corner and mix the
sounds at their volumes when they are rendered (`media.stitch`'s `pips` and
`sounds`); hiding the camera afterwards takes it out of the film, because it was
never in the recording. A browser plays at most 100%; louder is heard in the
film.

**Cut into sections by hand.** ✂ under a recording splits it at the playhead;
each section can be cut out, or given a camera of its own (hidden, or a
corner) instead of the clip's. Sections are the clip's `sections` -- start,
end, kept, camera -- over the version named by `sections_take` (a section
drawn over one version means nothing on another, which then plays whole).
Nothing is cut from the files: the page skips the cut sections as it plays and
switches the camera at each boundary, the preview plays each kept section from
the clip, and the film puts in only the kept ones (`stitch`'s `starts`), each
with its camera and its stretch of the subtitles (`media.shift_srt`). Taking a
section out is undone by putting it back. While anything in the tab is
playing, the page does not redraw it under you.

The pieces go up as they are made, so a closed tab or a dropped network loses
seconds, not the take; finishing joins each track's pieces in order and
encodes them on the CPU (H.265, 30 fps; the computer sound as AAC), beside the
card's queue. A clip that fails to encode keeps its pieces. Each recording is
a clip of the project, in the same timeline as generated shots, so the
preview, the film and the downloads work on it unchanged. Screen recording is
a computer's browser only (and the computer's sound is whatever that browser
can share: a tab's sound everywhere, the whole system's on Windows and
ChromeOS); in the Android app the camera also needs the app to grant it (it
grants only the microphone today).

What a recording gets afterwards, each on the CPU pool beside the card:
**subtitles** -- its speech sent to the house's speech recogniser (faster-whisper,
on its own card; tuned for speech, which is why lyrics go to the aligner
instead), kept on the version as a transcript and SubRip `.srt`, downloadable
and burnt into a film when asked (libass, DejaVu Sans) -- and **taking out its
long silences**: stretches below -35 dB for over 1.2 s are cut, leaving 0.3 s
either side so no word is clipped, as a new version with the original kept.
The silences are found in the microphone alone, and the camera and the
computer sound are cut at the same places, so the three stay together.

**Title cards and text callouts.** 🔤 Title adds a card to the timeline: a
title, a subtitle, a length (1-30 s) and colours (dark, light, olive); the
item's `card`. It has no versions and nothing is stored -- the film draws it
as a silent clip at the film's frame size when it is put together
(`media.title_card`), and the page's preview shows it as it will look. Video
generation, the storyboard and the progress counts leave cards out. A
recording's `callouts` are text boxes over stretches of it -- words, start and
end, and a spot (top, bottom, centre, a corner) -- placed with "＋ Text here" at
the playhead and "From here"/"To here"; the page shows them over the player as
it plays, and the film draws each as an overlay in its stretch
(`media.callout`, `stitch`'s `overlays`), within each kept section. Like
sections they belong to the version they were placed on (`callouts_take`):
cleaning the microphone keeps the timing and moves them, taking out silences
does not, and the page offers to move them.

👁 **Eye contact.** A recording's camera can have its eyes moved to the lens
over stretches its owner marks under the player (the item's `eyes`, on the
version they were marked on, `eyes_take`), or over the whole clip when asked;
never on its own -- looking away on purpose, at the keyboard or at somebody in
the room, is part of a recording. It is the card's work, queued like the rest
(kind `eyes`, model `liveportrait`), and run by the manager as a process of its
own (`studio/eyes.py`) that a cancel or a pause kills: a pause requeues it. The
result is a new version whose camera is new and whose screen, microphone and
computer sound are the same files (hard links); sections, texts and stretches
move to it.

How: LivePortrait (KwaiVGI, pinned in the Dockerfile; weights, ~630 MB,
downloaded on first use onto the checkpoints volume) renders the face crop with
only the eyes' expression keypoints (11, 15) shifted, and only the eyes are
pasted back -- the rest of the face is the recording's pixels. The gaze is
measured per frame (the pupils, landmarks 197/198, against their eyes' corners,
in eye widths), smoothed over ~0.25 s so reading's quick movements stay, and
the shift brings that to where a face looking into the lens has its pupils
(`LOOK`, the median of twelve clips: centred, 0.08 eye widths above the
corners' line). How far the pupils move per unit of shift is probed on a few
of the clip's own frames. Measured 2026-10-03 on GPU 1, about 5 frames a
second at 720p (a ten-minute camera track whole is about an hour; stretches
cost only their own length):

| case | gaze before | after |
|---|---|---|
| looking beside the camera (s18) | x −0.071 | x −0.001 |
| looking a little below it | y +0.018 | y −0.101 |
| already at the lens | — | barely moved (dead band 0.012) |

What went wrong on the way, and is guarded: one shift for the whole clip
pushed frames that already looked at the lens past it into staring eyes, so
the shift is per frame; moving the pupils of eyes nearly shut opened them into
a cartoon's, so blinks, half-shut eyes and eyes opened much wider than the
person's usual are left as recorded; a direction the face barely answers in
(probe gain under 4) is not corrected; the shift is capped. The render is
512 px for the face crop, so corrected eyes are a little softer than the
original on a large face; an unsharp mask and a tighter crop (1.8, against
LivePortrait's 2.3) give back some of it. Two passes stream the file -- a
camera track held whole is ~50 GB at 720p.

🎚 **Cleaning the microphone** makes another version with the voice cleaned
-- background noise taken out (a high-pass at 80 Hz, then FFT denoising that
learns the noise as it goes) and the loudness evened out to what video sites
play at (EBU R128, -16 LUFS) -- each optional (`media.clean_voice`). Only the
sound is re-encoded; the picture is copied, and the camera, the computer sound
and the frames are hard links to the original's files, so the version costs
the sound's size and deleting either leaves the other whole. Its timing is
the original's, so sections drawn over that version move to it.
A trimmed version needs its own subtitles; the transcript belongs to the
version it was made from.

With a transcript, ✨ asks the person's assistant for a title, a short
description and chapters -- where the talk changes subject, at the times the
transcript gives, the first at 0:00 (`/studio/api/describe`). They are edited
before they are kept on the clip, and copied as one text in the "0:00 Title"
form video sites read chapters from.

## A music video from a song

The 🎬 button on a song, voice or instrumental that has a take. The Studio
first **listens** to it (`studio/analysis.py`, a job in the card's queue like
any other): its own audio.cpp -- the `audio` unit, on the Studio's card --
separates the vocals (Mel-Band RoFormer) and places each word of the known
lyrics on them (Qwen3 forced aligner); librosa finds the beats; the lyrics' own
tags name the parts. Measured on a 90-second song: separation 23 s with the
model load, alignment 4 s. Forced alignment rather than transcription, because
the words are known -- the house's speech recogniser, tuned for short spoken
commands, heard one wrong line for the whole song. On the separated vocals,
every line boundary the aligner gave fell inside a measured pause in the
singing.

**A song longer than about a minute and a half is followed in windows.** The
aligner refuses more audio than its encoder takes ("audio encoder token count
exceeds max_source_positions": 90 s followed, 120 s refused), and until
2026-10-05 every longer song came back with the beat and no words -- both
270-second songs made here, without a word placed. `align_windows` follows
80 seconds at a time, each window ending in a pause in the singing; a window is
offered more lines than it can hold at the pace sung so far, keeps the lines
placed more than ten seconds before its end (a forced aligner squeezes text it
has no audio for into the end, so those are not trusted), and the next window
starts after the last line kept. The last window takes every line left.

The cuts then fall on the music (`plan_cuts`): a part of the song starting
within reach wins, then the nearest bar, then the nearest beat. Every cut is a
frame, the last is the song's end, and each shot is generated at least as long
as its cut (`h3_frames_at_least`) and read only up to it when the film is made
-- so the shots add up to the song to the frame, where rounding to H3's lengths
alone left a 90-second song half a second short. Alfred is given each shot's
time, its part and the words sung during it, and the music-only stretches as
such (`/studio/api/music-video`), and the shots land as ordinary shots marked
`exact`: the page shows their cut instead of a length slider, and the preview
stops each at its cut. The song becomes `settings.soundtrack`, so the film
dialog preselects it and mutes the shots' own sound.

The audio.cpp instance unloads its model five seconds after using it and holds
one at a time (`--idle-unload-ms 5000 --max-loaded-models 1`), and the manager
waits for `/v1/models` to say nothing is loaded before the next job: the card
is the video generator's. Two measured quirks: the aligner must be given 16 kHz
mono (given 44.1 kHz it reports seconds at the wrong rate), and a separation
request names a file the server opens, so the Studio's data is mounted in it at
the same path. Without the audio unit -- or for a song with no words -- the
cuts still follow the beat; only the words are lost.

The preview can be downloaded ("⬇ with the music"): the same video as a
file, rendered on the CPU beside the queue. Every shot is in place -- one not
made yet is a still card with its description (`media.placeholder`) for the
length it will have -- so the song runs under it unbroken, and every frame
carries a watermark (`media.watermark`, drawn with Pillow rather than ffmpeg's
drawtext, whose text needs escaping for any colon or quote in a description):
PREVIEW in a corner, and the shot, its time in the song and its version along
the bottom. It is a draft, so it is H.264 at a fast preset (`media.FAST`):
seconds where H.265 takes a minute, and playable in every browser. The film
itself stays H.265 and still leaves missing shots out; its song follows
each shot's place in the video (`media.follow`), so a gap no longer puts the
shots after it out of time with their words.

A version can be marked the favourite (⭐): it is the one used, and a new
version no longer takes its place.

It is slow: H3 measured ~5 card-minutes per second
of video here, so a three-minute song is hours. The dialog says how many from
`video_rate` in `/api/queue` (the median of this card's own shots), and the
queue's estimates scale with each shot's seconds (`Store.seconds_for_job`).

While it works: the shot on the card shows WanGP's own in-progress picture
(decoded from the latents on the CPU, written by the worker every few seconds,
`GET /api/jobs/<id>/preview`, the owner's only); ▶ Preview plays the chosen
takes in order in the browser with the soundtrack moved to each shot's start,
and a card with the description where a shot is not made yet. Every queued or
running item has its own cancel, and the Video tab a cancel for all of them.

While it works the bar is honest about what it knows. WanGP's steps place
it where there are steps; a stage with none -- ACE-Step's lyrics-to-music, a
model loading -- moves with how much of this kind of job's usual time on this
card has gone, never reaching the stage's end, because WanGP's own figure there
is not a measure (it says 100% as the stage starts, and a song sat at 95% for
five minutes looking stuck).

## Changing a song

✏️ on a song's version, two ways, each a new version (the one it came from is
kept, and the new one remembers the words it was sung with):

- **A part.** The song's lines, each at the time it is sung (the song is
  listened to first if it has not been). The lines ticked or rewritten set the
  stretch -- with 0.3 s of air either side -- and only that is made again,
  with the new words: ACE-Step's *repaint* on the audio unit (audio.cpp;
  WanGP's ACE-Step has no repaint route). Measured on a 20-second excerpt with
  3.6 s repainted: every second outside the stretch identical to the original
  (correlation 1.00), the stretch itself new (0.26-0.39), blending back at its
  edges. ACE-Step there is ~6 GB, so the manager lets the video generator go
  before a repaint; the next video job loads it again.
- **All of it, close to this one.** ACE-Step's *cover* mode on WanGP: the whole
  song again from the version, held to it by "how close" (Source Audio
  Strength, 50-95%), keeping the singer's timbre too if asked.

## Sheet music and practice

🎼 on a song's (or instrumental's) version writes out its parts -- a `score`
job, about a minute on the card for a 90-second song -- and then opens
`/studio/practice` for them:

- **Stems** first: HTDemucs on the audio unit (`htdemucs_q8_0`, 62 MB) splits
  the version into vocals, drums, bass and "other", where guitars and keys
  land. They become the practice page's play-along tracks: the song without
  its guitars and keys (`minus.mp3`) and those alone (`part.mp3`).
- **Notes** from the whole mix, not the stem: MuScriptor (`muscriptor_small_f32`,
  412 MB, audio.cpp's `midi` task) asked for acoustic, clean and distorted
  guitar and acoustic and electric piano. On the first song tried the mix told
  a strummed acoustic from a picked electric, and the separated stem heard it
  all as one acoustic and lost the riff.
- **The score** (`studio/score.py`), as MusicXML: guitar as notes over
  tablature with chord names, piano on two staves, one part per instrument
  heard more than a handful of times. The grid is fitted to the notes
  themselves -- the beat tracker said 123 bpm where the strums fell every
  0.2475 s (121.2), a second and a half of drift over the song -- and the bar
  starts where chords change. Tab is a string and fret per note, chosen a
  chord shape at a time along the cheapest path for the hand; a note the
  guitar cannot play stays in the notation and out of the tab.

The files sit beside the version (`takes/<song>/<version>-score/`) and leave
with it. The practice page draws the score in the browser with alphaTab
(staged in the portal as its module build: the classic build starts its
workers from `blob:`, which the portal's `'self'` policy refuses). It plays
with the song, the minus-one, the part alone, or the notes on a synthesizer
(count-in and metronome there), at 25-125 % speed with pitch kept, and a
stretch dragged across the score repeats. The cursor follows the real song
through alphaTab's external-media handler: the score is written at a
whole-number tempo, and the page maps it onto the song's by the ratio of the
two and the score's start. MusicXML (MuseScore opens it) and MIDI download.

It is written by ear from a generated recording: chords and rhythm are
usually right, a fast run may not be, and the page says so.

## History

Every project's words are under version control
(`studio/history.py`): a git repository in `<project>/.history/` with one
JSON file per shot, song and picture holding what a person writes in it --
descriptions, dialogue, sound, lyrics, style, prompts, titles, lengths, cast
-- plus the project's name and settings, the order of each section and its
own characters' text. Never a picture, clip or song, and never the list of
versions the card made. `git log -p` in the folder reads as the edits were
made.

Each save is a revision by whoever made it, with "(Alfred)" when their
assistant did (the portal sends `X-Studio-Via` for a member's own token). A
person's saves minutes apart fold into one revision (the page saves while
you type), and something typed and undone inside one leaves nothing. The
snapshot is taken when the save is made; only git runs behind the request.

🕘 History on the project lists the revisions and their tags. Each can be
looked at word by word, **undone alone** -- only what it changed, and only
where nothing changed it since; the rest is reported, not overwritten --
**gone back to**, making the project read as it did then, or **tagged**.
Undoing and going back are revisions too, so both can be undone. Nothing is
lost to them: an item that leaves the timeline -- by the page's ✕ as well --
keeps its full record, versions and all, in `<project>/.history-removed/`,
and the revision that brings it back brings them back (those whose files
still exist). A copy of a project keeps the history it was copied from.

## Deleting

A version (a take) is deleted with its 🗑: the clip or picture and the frames
taken from it leave the disk, and the item keeps its other versions. A file
somebody uploaded is deleted the same way from Files, and whatever pointed at
it -- a shot's start picture, a voice's sample -- lets go. Both are explicit
requests by id (`DELETE /api/projects/<p>/items/<i>/takes/<t>`,
`/uploads/<name>`) and ask first. A card's ✕ only takes the item out of the
project; its versions stay on disk until the project is deleted. That is on
purpose: the page saves the whole project, so a page holding an older copy
sends fewer items than there are, and a save must never be able to delete a
file.

## The helper

💬 **Help** in the Studio's header opens a panel that answers questions about
using the Studio -- where to click, what something does -- in the page's own
words. It is the house's own model (the vision model the frames are reviewed
with, `assistant.models.vision`, through `/studio/api/help`), given
`services/home-core/local/studio_help.md`: a guide written for people, not for
the code, which ships with the portal. With it go the tab and kind of project
the person is in, the last few turns of the conversation, and a glossary of the
page's labels from the catalogues (English, as the guide names them, beside
what this person's page shows), so a Spanish page is answered with its Spanish
buttons. Nothing leaves the house. **Keep the guide current when the page
changes**: the helper knows only what it says, and says the Studio cannot do
what the guide leaves out.

## Optional, and what off means

`home-studio` is off in the example and arrives off on an upgrade
(`NEW_SERVICES` in deploy.py -- without that, a config with no block would
read as on and build an 18 GB CUDA image). Off is off everywhere, not only
the container:

- the portal gets no `STUDIO_URL`, answers `/studio` with "not configured"
  and leaves Studio out of the apps menu;
- the assistants lose the `studio` skill (`when_service` on both units), so
  it is not in any prompt;
- a drawing role still set to `studio:…` exports nothing and the drawing
  skill says it has no model, rather than posting to a door that is closed;
- the portal's dashboard has no Studio tile (on, it is a `basic` tile to
  `/studio`, left out for someone away while it is house-only).

## Where things live

Everything on the big disk (`/mnt/data`), nothing on the system SSD except
the container image:

    <paths.state>/home-studio/models          WanGP checkpoints (~100 GB), backup: skip
    <paths.state>/home-studio/data/projects   <login>/<project>/ -- project.json, takes/, uploads/, renders/,
                                              .history/ (the words' git), .history-removed/
    <paths.state>/home-studio/data/queue      the queue, so a restart resumes it
    <paths.state>/home-studio/data/logs       worker.log: WanGP's own console

`paths.state` is on the big disk on this house (`/mnt/data`); only the image
(~20 GB) is on the system SSD.

What is kept is compressed, on the CPU, as each take is filed
(`studio/media.py`): songs and voices as MP3 (VBR ~190 kbps -- the generators
write WAV at ~10 MB a minute, and WAV takes from before this are converted
once at start-up), and every shot and film as H.265 (`X265`, CRF 23, tagged
`hvc1`), about half the H.264 the generator writes. The price of H.265 is
playback: phones, the Android app and Safari play it; Firefox and most Linux
desktop browsers do not, and show a video that will not start. A retouch hands
the generator an H.264 copy of the shot, never the kept file.

**A film to publish.** The film dialog asks what the file is for: H.265 (the
kept film above) or **H.264** -- High profile, 4:2:0, a keyframe every two
seconds, AAC at 48 kHz, CRF 19: what video sites ask for, playable everywhere,
about twice the size (`media.H264`). And at what size: the clips' own, or
**1080p** / **720p** with the film's shape kept, so a vertical film is
1080x1920 (`media.fit_size`). A published film's name and record carry its
format and size (`...-h264-1080p.mp4`). The page remembers the last choice.

## Which model draws

Two qualities, chosen by the household on 2026-12-23 from the same eight
requests drawn by each model, one seed (RTX 3060, checkpoints on an SSD):

| | H3-Image | FLUX 3 Klein | Z-Image (until then) |
|---|---|---|---|
| Time once loaded | ~200 s at 2368x1760 | ~45 s at 1344x1024 | 23 s |
| People, photographs | most real | very good | good, less detail |
| Spanish in quotes | right | right | 2 of 3 with a wrong letter |
| Labelled plant diagram | the only one with every line on its part | one line wrong | one line wrong |
| Same character from a picture | best (204 s) | good (85 s) | FLUX.2 klein 4B: good (38 s) |

`normal` (nothing said) is FLUX 3; `high` is H3-Image, drawn at twice each side:
its makers warn of broken faces and hands below 4 megapixels. A picture item
carries `quality`, the page has a selector, and the assistant's `images` skill
decides by what was asked. A take and a job say the `model` that made them.

**High quality is never waited for on the line.** The drawing door answers
"queued" at once, and the portal puts the picture in the conversation that
asked when the Studio says it is done (`_studio_picture_deliver`).

**H3-Image wants the picture written out** -- 80 to 150 words. From a short
request it adds things nobody asked for.

Licences: FLUX 3 Klein is under the FLUX Kommunity License (free for personal,
non-commercial use; commercial output only under its revenue limit). H3 and
H3-Image are under MiniMax's community licences, which exclude the EU, the UK,
South Korea and the US, and ask products built with them to say so. Read them
before using a picture commercially.

## Where the checkpoints live

On an SSD. This WanGP keeps part of a big model on disk and reads it again at
every step, so on a hard disk the disk sets the speed: a video ran at half speed
with the disk at 90% for half an hour, and a picture that takes 1.8 s a step took
23. `<paths.state>/home-studio/models` can be a link to a folder on a faster disk
(~100 GB); they are downloaded again on demand and never backed up.

## Settings

`services.home-studio`: `enabled`, `port` (21035), `gpu`, `gpu_device` (the
card it owns; "0" by default, the free one on a machine with two), `idle_s`, `mem_limit` (the container's RAM cap, 36g: H3 streams
weights through RAM, and an out-of-memory must stay its own). `dns.studio`
names its host for the portal. WanGP is pinned (`STUDIO_WANGP_REF`, the
Dockerfile's `WANGP_REF`): bump it on purpose and measure again.

## Measurements

Filled in by the prototype (RTX 3060 12 GB, 62 GB RAM, `--profile 5`,
`--attention sdpa`, CUDA 13):

| Job | Settings | Time | Peak VRAM | Peak RAM |
|---|---|---|---|---|
| image | z_image 1024×1024, 8 steps | 62 s (model already on disk; 6.8 s of it loading) | 5.1 GiB | 13.1 GiB |
| song | ACE-Step 1.5 turbo + 1.7B LM, 60 s, Spanish, int8 on Triton | 324 s (63 s loading) | 2.9 GiB | 8.6 GiB |
| video | H3 FL2VA pruned int8 + Q2_K text encoder, 832×480, 124 frames (5.2 s), 20 steps | 1506 s (457 s of it loading, cold) | 3.9 GiB | 28.4 GiB |
