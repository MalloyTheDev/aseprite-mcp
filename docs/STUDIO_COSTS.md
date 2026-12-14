# What a studio piece costs

These are recorded runs, not projections: nine runs of Aseprite Studio, each one conversation
with the prompt shown in its row, recorded by the studio itself (every request's token
counts, its cost, the review pass, and each tool call and whether it failed). Token counts, request counts and times are measured; the
cost column is the studio's own figure, computed from those tokens and the list prices, so
check it against your bill in the Console. The pictures
are in the [README](../README.md); they can be rebuilt from the recorded tool calls with
[`scripts/showcase/studio/replay.py`](../scripts/showcase/studio/replay.py), and every
number below is computed from the recordings by
[`scripts/showcase/studio/costs.py`](../scripts/showcase/studio/costs.py), which can also
check this page against them (`--check docs/STUDIO_COSTS.md`).

Read the caveats at the end before comparing any two rows.

## Every run

All token columns are totals for the whole conversation, the review pass included.
"Input" is the part of the prompt that was not read from the cache, which is why it is so
small. "Requests" are requests to the API: each round of tool calls is one. "Wall time" runs
from the first message to the last save, so it includes the review pass and any time spent
waiting; the knight's conversation was reopened on a later day, so it has no honest wall
time. "Compactions" are the times the studio summarised the older part of a long
conversation to keep going (see [What it costs](STUDIO.md#what-it-costs)).

| Piece | Model | Effort | Size | Frames | Requests | Input | Output | Cache read | Cache write | Wall time | Cost | Review pass | Tool calls | Tool errors | Compactions |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| chest | Opus 5.5 | medium | 48x48 | 1 | 11 | 26 | 31,152 | 525,139 | 71,492 | 9:37 | $1.09 | $0.05 | 16 | 1 | 0 |
| potion | Opus 5.5 | medium | 32x32 | 1 | 6 | 16 | 8,152 | 208,626 | 13,630 | 4:46 | $0.27 | $0.07 | 6 | 0 | 0 |
| campfire | Opus 5.5 | medium | 32x32 | 6 | 21 | 357 | 39,010 | 1,119,656 | 99,452 | 9:57 | $1.50 | $0.49 | 36 | 1 | 1 |
| knight | Opus 5.5 | medium | 32x32 | 4 | 16 | 343 | 37,875 | 844,410 | 85,920 | n/a (resumed) | $1.36 | $0.48 | 33 | 0 | 1 |
| dungeon | Opus 5.5 | medium | 160x112 | 1 | 25 | 375 | 60,865 | 1,566,822 | 158,760 | 15:56 | $2.33 | $0.20 | 25 | 0 | 1 |
| potion_sonnet | Sonnet 5.5 | medium | 32x32 | 1 | 10 | 24 | 10,525 | 338,329 | 44,450 | 2:06 | $0.25 | $0.06 | 10 | 5 | 0 |
| potion_fable | Fable 5.2 | medium | 32x32 | 1 | 5 | 14 | 9,234 | 141,344 | 43,039 | 2:13 | $0.83 | $0.18 | 5 | 0 | 0 |
| mage_opus | Opus 5.5 | medium | 48x48 | 10 | 38 | 698 | 90,837 | 2,103,429 | 222,842 | 18:25 | $3.35 | $0.98 | 58 | 1 | 2 |
| mage_fable | Fable 5.2 | medium | 48x48 | 10 | 22 | 664 | 78,845 | 1,110,259 | 219,169 | 15:10 | $5.57 | $0.15 | 75 | 1 | 2 |
| **All nine** | | | | | 154 | 2,517 | 366,495 | 7,958,014 | 958,754 | | **$16.55** | $2.66 | 264 | 9 | 7 |

The prompts describe the piece and its look: size, subject, view, light and materials.
The animated pieces name their frame counts (the mages, two tagged animations); the
dungeon asks for a 16x16 tileset laid out into a 10x7 room. They are the maintainer's own
words and are kept in [`scripts/showcase/studio/data`](../scripts/showcase/studio/data).

## The same prompt on different models

The three potions are one prompt, and so are the two mages. The pictures are in the README;
look at them rather than at this table to judge them.

| Prompt | Model | Requests | Output tokens | Tool calls | Cost | Review pass |
| --- | --- | --- | --- | --- | --- | --- |
| Health potion, 32x32 | Sonnet 5.5 | 10 | 10,525 | 10 | $0.25 | $0.06 |
| Health potion, 32x32 | Opus 5.5 | 6 | 8,152 | 6 | $0.27 | $0.07 |
| Health potion, 32x32 | Fable 5.2 | 5 | 9,234 | 5 | $0.83 | $0.18 |
| Fire mage, 48x48, 10 frames | Opus 5.5 | 38 | 90,837 | 58 | $3.35 | $0.98 |
| Fire mage, 48x48, 10 frames | Fable 5.2 | 22 | 78,845 | 75 | $5.57 | $0.15 |

One run each. Which model costs more on one prompt says little about the next: the Fable
mage made 22 requests to the Opus mage's 38, and more tool calls, and cost more. Fable 5.2's input, output and cache-write
prices are twice Opus 5.5's; cache reads cost the same.

## The same prompts through the MCP server

The nine prompts were drawn again through the plain MCP server, by the same model, in an MCP
client on a subscription (see the [README](../README.md#the-same-prompts-through-the-mcp-server)).
A subscription has no per-piece price, so the right-hand columns count tool calls and the
minutes the artist noted, not dollars. The numbers are in
[`scripts/showcase/mcp/stats.json`](../scripts/showcase/mcp/stats.json), written from the
records by `scripts/showcase/mcp/stats.py`.

| Piece | Model | Studio cost | Studio wall time | Studio tool calls | MCP tool calls | MCP minutes (self-reported) |
| --- | --- | --- | --- | --- | --- | --- |
| chest | Opus 5.5 | $1.09 | 9:37 | 16 | 31 | 5.7 min |
| potion | Opus 5.5 | $0.27 | 4:46 | 6 | 22 | 2.5 min |
| campfire | Opus 5.5 | $1.50 | 9:57 | 36 | 29 | 2.8 min |
| knight | Opus 5.5 | $1.36 | n/a (resumed) | 33 | 44 | 4.2 min |
| dungeon | Opus 5.5 | $2.33 | 15:56 | 25 | 31 | 2.9 min |
| potion_sonnet | Sonnet 5.5 | $0.25 | 2:06 | 10 | 14 | about 2 min |
| potion_fable | Fable 5.2 | $0.83 | 2:13 | 5 | 9 | about 2 min |
| mage_opus | Opus 5.5 | $3.35 | 18:25 | 58 | 108 | 9.1 min |
| mage_fable | Fable 5.2 | $5.57 | 15:10 | 75 | 75 | about 6 min |

Read it with these caveats:

- **Different sessions, one run each.** The studio runs and the MCP runs are separate
  sessions with different clients, and each piece was drawn once
  per route. Neither column is a repeat of the other.
- **The minutes are self-reported.** The MCP minutes are the artist's own clock notes, not a
  measurement ("about" where the note said so). The studio wall time is measured and
  includes its review pass and any waiting.
- **Tool calls are not the same thing.** The studio counts the calls its agent made
  including reads; the MCP count is every call recorded, reads and previews included, and
  an agent in an MCP client can run code, and all three models wrote small helper scripts
  to compute some or all of the pixel maps they sent (the studio's agent has no code
  execution; the helper scripts are not in the repository). A call can therefore carry more
  drawing than a hand-written one. Which tools each piece used (the ones the
  server accepted) is in the README's table and in
  [`scripts/showcase/mcp/stats.json`](../scripts/showcase/mcp/stats.json), counted from the
  recorded calls in [`scripts/showcase/mcp/records/`](../scripts/showcase/mcp/records).
- **No ranking.** None of this says which route draws better or is cheaper for you: one is
  billed per use on an API key and the other runs inside a subscription.

## Prices

Dollars per million tokens, as the studio prices a request (`PRICES` in
[`agent.py`](../src/aseprite_mcp/studio/agent.py)). They are Anthropic's list prices as of
December 2026; check the [pricing page](https://www.anthropic.com/pricing) for today's. A
cache write costs 1.25 times the input price, a cache read 0.05 times for Opus and Sonnet
and 0.025 times for Fable. Haiku 5.5 is priced higher, at $0.50 input and $2.50 output, for
a request whose prompt is over 100,000 tokens; no run here used it. Recomputing every run's
cost from its token counts at these prices gives the recorded cost to the cent.

| Model | Input | Output | Cache write (1.25x input) | Cache read |
| --- | --- | --- | --- | --- |
| Opus 5.5 | $4.00 | $20.00 | $5.00 | $0.20 (0.05x input) |
| Sonnet 5.5 | $2.00 | $10.00 | $2.50 | $0.10 (0.05x input) |
| Haiku 5.5 (prompts up to 100,000 tokens) | $0.10 | $0.50 | $0.125 | $0.01 (0.1x input) |
| Fable 5.2 | $8.00 | $40.00 | $10.00 | $0.20 (0.025x input) |

## Where the money goes

Of the six Opus 5.5 runs, which are priced alike:

| Where the money goes (6 Opus 5.5 runs, $9.90) | Cost | Share |
| --- | --- | --- |
| output | $5.36 | 54% |
| cache writes | $3.26 | 33% |
| cache reads | $1.27 | 13% |
| fresh input | $0.01 | 0% |

Output is the largest share, the history the studio writes to the cache the next, and
reading it back the smallest of the three. A request that adds to a long conversation
writes the new part once and then reads the whole prefix on every request after, which is
why a run of many small tool calls costs more than its output suggests.

What the output is made of cannot be split exactly: the studio saves a summary of the
model's thinking, not all of it, and the usage the studio records is one output count.
By characters of what was saved:

| What the model wrote (characters saved, 6 Opus 5.5 runs) | Characters | Share |
| --- | --- | --- |
| Thinking (as saved) | 126,459 | 50% |
| Tool-call arguments | 109,438 | 43% |
| Replies | 17,487 | 7% |

## What has been done about cost since these runs

The nine runs above were made before the changes below. They are in the studio now, and
none of them has been measured: no piece has been run again to see what it costs with them.
Read the list as what was done, not as what it saved.

- **Summarising later.** The conversation is summarised once it passes 300,000 tokens for
  every model but Haiku 5.5, which keeps 80,000 because it charges more for the whole of a
  request over 100,000 tokens. The others charge the same per token at any length, so a
  summary there is only an extra request, and the pictures seen before it have to be
  rendered again.
- **A shorter review pass.** A review pass is at most 6 model steps, not 12, and what the
  last pass cost is shown beside the review switch.
- **The system block cached for an hour**, not five minutes. A pause longer than five
  minutes between turns no longer pays for it again. An hour write costs twice the input
  rate, and the meter counts it at twice.
- **Tool results kept smaller in the conversation.** The schema tag and the list of
  suggested next steps are dropped, workspace paths are written relative to it and the
  JSON is on one line. The activity log is unchanged.
- **Shorter tool descriptions**, and guidance that names `render_preview` with `frames` for
  looking at an animation in one call instead of one call per frame, and that asks for the
  rows to be worked out in the map itself rather than planned at length first.
- **A price beside each model in the picker**, so the cost of a choice is visible where
  it is made. The model and effort are kept with each conversation.

These changes are implemented and not yet measured, so this page claims no saving from
them. One of them costs a little: the hour cache writes the system block at twice the input
rate, where a five-minute write is 1.25 times, so on a single continuous turn it costs
slightly more, and it pays off when a session pauses for more than five minutes. The
default model and effort have not changed and will not until runs with these changes have
been measured.

## Caveats

- **One run per piece.** Costs vary from run to run, sometimes a lot: how many rounds a
  piece takes depends on what the model draws and what it decides to fix.
- **Medium effort throughout.** A different effort setting changes how much the model
  thinks, and so the cost.
- **No ranking.** The numbers say what each run cost. They do not say which model draws
  better, and nine runs could not. The prompts differ in difficulty, so only the potions
  and the mages are comparable at all.
- **The review pass is included.** The default review pass looks at the finished frames and
  may redraw; its cost is in the Cost column and shown separately beside it.
- **Totals** are for these nine runs: $16.55 across 154 requests.
  They come from the studio's own price table; Anthropic's usage page is the record.
- **The studio is a beta**, and so is its cost accounting. The monthly limit on your key in
  the console is the limit that cannot be bypassed.
