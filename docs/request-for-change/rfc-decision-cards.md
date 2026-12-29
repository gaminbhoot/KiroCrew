---
title: Decision cards, a Bot's question that every dashboard tab shows in one tray
status: draft
author: buluoray
created: 2026-12-21
last-audited: 2026-12-21
audited-at: 06abf428cf
doc-pr: 51247
implementation-prs: [51247]
tracking-issues: [51244]
supersedes: []
superseded-by: []
---

# RFC: Decision cards, a Bot's question that every dashboard tab shows in one tray

- Status: draft. The code ships in the same PR as this document,
  [#51247](https://github.com/kirodotdev/KiroCrew/pull/51247), behind the `decision_cards` Feature
  Preview, off by default. Answers [#51244](https://github.com/kirodotdev/KiroCrew/issues/51244).
  Acceptance requested from a maintainer.
- Code facts are measured at `06abf428cf` (the PR head).

## Summary

A Bot that needs the person to pick between a few answers opens a **decision card** from its own chat and keeps
working. A card holds a title, one to four answers and, optionally, a short evidence page the Bot wrote. The
gateway keeps every open card, so every dashboard tab shows the same list in one tray at the bottom of the window,
on every page. When the person picks an answer, the gateway sends one message into that Bot's own chat. An answer
is never a tool approval and never reaches another chat.

The whole feature sits behind the `decision_cards` Feature Preview, which is off by default. Off, nothing changes
for anyone.

## Motivation

### Current state

A Bot has two ways to put a choice to the person today:

1. It ends a message with an `[OPTIONS: ...]` line.
2. It raises an `ask_question` card, which blocks its turn until the person answers.

Both live in that Bot's chat and nowhere else.

### Problem

A person who runs several Bots cannot see, in one place, what is waiting on them. They have to open each chat to
find the questions. A question also scrolls out of view once the Bot keeps working. Nothing on the gateway holds
the open questions, so a second browser tab has no list to read, and a restart loses every question the person has
not answered yet.

## Goals

- A Bot opens, lists and withdraws its own cards with three tools.
- The gateway keeps the open cards on disk, so they survive a restart.
- Every dashboard tab shows the same open cards from every Bot, in one tray, on every page.
- An answer reaches the card's own Bot exactly once, as one message in that Bot's own chat.
- An answer is never taken as the answer to a tool approval, a permission prompt or a question card.
- With the preview off, the feature reads nothing, writes nothing and changes no existing behaviour.

## Non-goals

- Approval cards (a pending tool approval shown in the tray). That is later work, under the same switch.
- Cards from any chat other than a Bot's own chat with the owner: plain sessions, conductor chats, workers,
  subagents, apps and messaging channels.
- Answering several cards at once (a list view with one-tap or answer-all controls). That is later work.
- Listing decision cards on a Bot's Dashboard page (the `waiting` fold) or in the notification drawer.
- A desktop window for the cards.
- Moving or resizing the tray.

## Design

### 1. What a card is

A Bot opens a card with these fields. `validate_open` in `src/kiro_crew/dashboard/decision_cards.py` checks every
one of them, and refuses a field that is too long with `400 invalid_card`. It never cuts the text.

- `kind`: one of `choose`, `go`, `value`, `confirm` (`KINDS`).
- `title`: one question, at most 120 characters (`TITLE_MAX_CHARS`).
- `subtitle`: optional, at most 240 characters (`SUBTITLE_MAX_CHARS`), for what this is about and why it is asked now.
- `answers`: one to four (`MAX_ANSWERS`). Each answer has:
  - an `id` that matches `[a-z0-9][a-z0-9_-]{0,31}` (`_ANSWER_ID_RE`), unique on the card; `later` is reserved;
  - a `label`, the button text, at most 24 display units (`LABEL_MAX_CHARS`). A Chinese, Japanese or Korean
    character, a full-width character or an emoji counts 2, a combining mark or joiner counts 0, any other
    character counts 1 (`display_width`). So 24 units are 24 Latin letters or 12 Chinese characters. The label is
    also the reply the answer sends, so what the owner reads on the button is what the Bot reads. No two answers of a
    card have the same label;
  - an optional `effect`, one sentence on what happens if the answer is picked, at most 60 display units
    (`EFFECT_MAX_CHARS`). On a card with two answers that send at one press it stands in the answer's button, under
    its label, and nowhere else;
  - an optional `hint`, a few words under its picture or name, at most 16 display units (`HINT_MAX_CHARS`). An
    answer has an `effect` or a `hint`, not both;
  - an optional `picture`, for a choice that is made by looking: an SVG or a small PNG, JPEG or WebP as a
    `data:` URL, at most 48 KiB (`PICTURE_MAX_BYTES`). Every answer has one, or none has;
  - an optional `final` flag, for an answer that cannot be taken back: it deletes, publishes, sends to other people
    or spends money. A card with one never sends at one press and shows no answer as recommended. The Bot sets the
    flag; no word in a label is read for it;
  - an optional `recommended` flag. At most one answer may set it. A label that writes "recommended" (or 推荐)
    into itself is refused, because the flag draws the badge.
- A Bot may still send `send` on an answer, or `later` or `later_send` on the card. The open is not refused and they
  are ignored.
- `body_html`: optional evidence, at most 128 KiB as UTF-8 (`BODY_MAX_BYTES`), drawn between the title and the
  answers. The Bot designs it: HTML with a `<style>`, inline SVG, tables and `data:` images. A page of plain text
  elements alone is drawn by the dashboard itself.
- `look`: optional, the card's own colours (`surface`, `ink`, `muted`, `accent`), corner `radius`, title type
  (`sans` or `serif`) and `art`, an SVG of at most 16 KiB (`ART_MAX_BYTES`) behind the whole card. A card without a
  look takes the four colours of the Bot's own Dashboard page when that page's theme sets them
  (`panel_look`), and the dashboard's own colours otherwise. It never guesses. Contrast with `surface` is measured
  at open: at least 7 for `ink`, 4.5 for `muted`, 3 for `accent`. A lower one refuses the open with its number.
  `art` shows in full only in the card's outer 6 px, where the dashboard writes nothing. Inside, no point
  of it shows at more than one fifth, and a fainter mark stays as drawn. A look with `art` must keep 4.5 for `ink` and 3 for `muted` over the darkest and the lightest it can be there.
- `chart`: optional facts the dashboard draws (`src/kiro_crew/dashboard/decision_card_chart.py`): `checks` (rows
  that each say `ok` or `bad`) or `changes` (rows of what is set now and after). A fault refuses the open and names
  the field and what to send instead; the chart is never dropped. The gateway also takes `scale` (values against an
  upper limit), `timeline` (rows of local times) and `big` (one reading before and after), which the tool does not
  offer: a Bot draws those itself.

The Bot designs the evidence and the look. The dashboard draws who asks, the title, the answers, the reply box
and the close button, and a Bot cannot change what those say or do.

A card whose fields are valid is still refused when it would be hard to read
(`src/kiro_crew/dashboard/decision_card_checks.py`). The refusal tells every fault at once, with the part to use
instead, and the Bot opens the card again. A card already stored is never checked again.

- It shows no evidence: no `chart`, no `big`, no drawing, big number or `pre` in the page, and not every answer has an
  `effect`, a `hint` or a `picture`.
- The words its page shows count more than 100 (`READING_MAX`): a Chinese, Japanese or Korean character counts 1, any
  other word 1.5. A `pre` and the closing line with the time of the check count nothing.
- Its page stands taller than 300 px on a phone or on a computer (`EVIDENCE_MAX`). A drawing is measured in a picture of
  the card, before anything is saved, and a few pixels are allowed for the fonts of the person's browser. When no
  picture can be taken the card opens, and what does not fit scrolls. The height of a plain page is an estimate from
  its lines, so it is refused only over 340 px, and the refusal says that it is an estimate.
- Its page is a picture with no words, and no `aria-label`, `alt` or SVG `title` says what it shows.
- Its plain page has paragraphs in a row that open with a bold label.
- Its `checks` has more than four rows.

Text limits count code points after redaction, so a Chinese line gets the same room as an English one. The label is
measured in display units, because it must fit a button, and so are `effect` and `hint`. The tool description in
`src/kiro_crew/mcp_mate_decision_cards.py` states the same limits, so a Bot that never reads the skill still sees
them.

`src/kiro_crew/dashboard/decision_card_page.py` checks the page (`check_page`). It lists what is allowed and refuses
the rest:

- A **plain** page holds only `p`, `br`, `b`, `strong`, `i`, `em`, `ul`, `ol`, `li`, `code`, `pre`, `a`, and `h1` to
  `h6` (`PAGE_ELEMENTS`), with no `style` and no `class`.
- A **drawn** page may add layout elements, tables, `img` with a `data:` URL, `style` and SVG (`DRAWN_ELEMENTS`). It
  holds no script, link, form, event attribute, outside address, `@import` or animation.
- Neither holds a comment, a declaration, a control character, an `<mcwidget>` block, or text between a table's cells.

### 2. Who opens a card

Only a Bot, from its own chat with the owner. The Bot has three tools on the `kirocrew-mate` server
(`src/kiro_crew/mcp_mate_decision_cards.py`):

1. `decision_card` opens a card and returns at once. The Bot does not wait.
2. `decision_card_list` lists the Bot's own cards, open or being answered, with age and expiry, so the Bot finds
   them again after a compaction or a restart.
3. `decision_card_withdraw` takes one of its cards back, for example when a message the person typed settles it.

The tools call `POST /api/agent-decision/open`, `POST /api/agent-decision/list` and
`POST /api/agent-decision/{card_id}/withdraw` (`src/kiro_crew/dashboard/handlers/decision_cards.py`). These are
strict internal paths. The caller is the session the transport attests, and that session must be a Bot's own chat:
the chat's agent must equal the Bot the session is bound to (`_caller_thread`). Anything else gets
`403 not_a_bot_thread`. A card names no target. It always goes to the caller's own chat.

The tool makes the `card_id`, so a retry after a transport error opens the same card, not a second one. The tools
are granted by default (`src/kiro_crew/agent_parts/spec_grants.py`, `src/kiro_crew/config/defaults.json`), because a card spends nothing and asks the person
nothing by itself. The `decision-cards` skill (`src/kiro_crew/builtin_skills/decision-cards/SKILL.md`) tells a Bot
when a card is the right ask and when a plain question in chat is better, and says a card is never for a tool
approval, a permission or a credential.

### 3. Where the gateway keeps cards

The store (`DecisionCardStore` in `src/kiro_crew/dashboard/decision_cards.py`) keeps
`decision-cards/decision_cards.json` under the data home. Each change is appended to `decision_cards.log` beside it
(`src/kiro_crew/dashboard/decision_cards_log.py`), so it costs its own size and not that of every open card; the
file is written whole again once the log outgrows it, and at a planned stop, so that an older gateway, which reads
only the file, finds every card. A log that does not follow the file on disk is kept aside, not applied. A change is on disk before the Bot is
told or a tab is pushed; a change whose write failed reaches neither.

Every record carries a keyed MAC under a vault subkey, through the signed-file code the change-card store also uses
(`src/kiro_crew/dashboard/signed_json_store.py`). On load, a record the gateway did not write, or one edited since,
is dropped, and the rest load.

There is no limit on the number of cards. Size limits hold instead:

- The whole file is at most 24 MiB (`STORE_FILE_MAX`), the most a restart reads back. An open that would make the
  file larger is refused with `409 decision_card_limit`, and the one writer refuses any file over it.
- One chat's open cards may take at most a quarter of that, 6 MiB (`BOT_SHARE_MAX`), so one Bot cannot fill the
  store for every other Bot. Past it, an open gets `409 decision_card_bot_limit`. A chat's first card always fits.

The page, the `art` and the answer pictures are kept in the record apart from the rest (`LONG_PARTS`). An answer
writes none of them again, so it costs about 0.6 to 1.1 KB on disk however large they are.

Every Bot string is redacted at open. The page is also checked as the dashboard will read it, decoded
(`decoded_parts`): a page that still holds a credential or a private link once decoded is refused.

### 4. One tray in every tab

`GET /api/decision-cards` lists the open cards of every Bot for the owner's dashboard. The gateway pushes the
`decision_cards_changed` event (`WS_EVENT`) over the owner's sockets whenever the list changes. Every tab reads the
same list in the same order, and a list carries a version that only rises, so a tab keeps the newest list it was
handed.

The dashboard mounts one tray (`DecisionTrayMount` in `website/src/App.tsx`, code in
`website/src/decisionCards/tray/`) at the bottom of the window, on every page. It holds the owner's open cards
from every Bot. A count on the left shows the waiting Bots and their number. A card opens in place and shows who it
is from, the question, the answers as one choice, "Type a reply" (a box in the card for the owner's own words, sent
as its answer), and Send. A swipe on a phone, or the Left and Right keys, goes from an open card to the one beside it;
neither ever sends an answer. An open card closes with Minimize, Escape or a press beside it. A finger that pulls it
down only scrolls what the card holds: a pull that closed it was often made by mistake.
On a phone an answered card gives up its place in the row the moment it takes off. Every other card goes to its new place
at once, together, so none leaves the screen and comes back.
The tray minimizes to a pill with the count in the top bar. On a phone's Bot page the
pill hangs under the Bot's name. Where the top bar has no room or no place for it, it hangs under the page's title, or
under the bar when the page has no title. Every number the tray's layout and motion share is in `website/src/decisionCards/tray/constants.ts`.

The tray stands over the page and takes no room from it, on a computer and on a phone. It is
minimized until the owner opens it or a new card comes while they are not using a chat's input box. A card that comes
while they are only raises the count, and brings the tray up once they are done. No card does so twice.

The tray has one setting, kept per browser (`traySettings.ts`): which end of the row a new card takes. Its button
stands under Minimize in the tray. On a phone it stands beside Minimize at the window's bottom right, under the open
card, and no card moves it. That place is decided.

A bin stands in the same line, for a question the owner will not answer. It is there only while a card is open, and
means that card. The first press asks: the key turns red and a red line stands round the card. A second press sends
it. A press anywhere else, another card or a few seconds take the question back. The card then shrinks and fades
where it stands, with a grey bin and no tick, because it is not an answer.

`GET /api/decision-cards/{card_id}/frame` returns a card's page, `art` and answer pictures as stored. The dashboard
draws a plain page with `CardPageText` and a drawn page in a locked frame, `CardFrame` (Security and privacy). The
evidence, the page and the `chart`, is on the card as it opens. A long one scrolls
inside the card, and the title, the answers and Send stay in view.

### 5. What an answer does

An answer is not a route of its own. The browser posts `POST /api/chat` with `origin: "decision_card"`, the card id,
the answer id and a server-minted `sendId`. For an answer of the Bot's it sends no text. For a reply the owner typed
the answer id is `_typed`, and `message` holds the words. The gateway (`answer_text_or_refusal`):

1. takes the answer's label from the card, or the typed words as they are (only blank ones are refused);
2. checks that the card belongs to the chat the request names (`403 card_target_invalid` if not), and that the chat
   is the same chat that opened it, not a new chat reopened under its name;
3. runs the checks a Dashboard card's send gets (`card_send_refusal` in `card_send.py`): the owner's dashboard, an
   existing Bot chat, the text rules. It skips the per-Bot "one-click sends" switch, because the host draws a
   decision card's buttons from the card's own answers, and it never refuses a busy chat: while the Bot works, the
   answer is steered into its turn or queued for the next one, by the same rule as the owner's own composer send and
   the owner's busy-send choice for that chat (`decision_cards_busy.py`). It is queued, not steered, while the chat
   has an open approval, permission prompt or question, and its row retires no question card. A busy chat's answer is
   saved in that chat's queue on disk before the press is told it was taken. When the saved queue has no room, or the
   save fails, the answer is refused and the card stays open in its place.

The turn reads `[Decision card: <title>] <label>` (`decision_turn_tag`). It is one message in that Bot's own chat.
It is never an approval and never reaches another chat.

A card the owner will not answer goes the same way, with the answer id `_declined` (`DECLINED_ANSWER_ID`). The words
are the gateway's own (`DECLINED_WORDS`), whatever the send says: not answered, not a yes, not the recommended answer.
The Bot skips the step that needed the answer, does not open that card again, and goes on with the rest. A
question the owner leaves alone is not that: its card stays open until it is answered, withdrawn or expires. The chat
keeps one line, "Not answered: <title>".

An answer marked as an agent's send is refused
(`decision_answer_not_person`), and so is one with an `Idempotency-Key` (`decision_answer_idempotency_key`).

Two tabs cannot both answer one card. The first press reserves the card as `sending` on disk before the send runs;
a second press gets `409 decision_card_answering`. The answer's row names the card. A card leaves `sending` only on
evidence: it opens again only when the chat refused the answer before its row was written, and it is finished only
once that row is in the chat's transcript on disk (`settle_sending`).

### 6. Restart, withdraw and expiry

- **Restart.** Open cards load back from the file. The gateway settles `sending` cards at startup from the chat's
  transcript. A restart reopens a `sending` card only when its record says that no turn read its answer. If an
  old copy of the file brings back a card that was already answered, a press gets `409 decision_card_answered`, so the Bot gets one answer, not two.
- **Withdraw.** A Bot withdraws its own card with `decision_card_withdraw`. A message the person types into the
  chat leaves the cards open; the Bot reads it and withdraws a card the message settles.
- **Expiry.** A card leaves the list seven days after it opens (`CARD_TTL_SECS`, `7 * 24 * 3600` seconds),
  `sending` cards included. The number is a proposal.

## Security and privacy

- **Caller check on every route.** The owner's list and page routes (`_owner_refusal`) and the answer
  (`card_send_refusal`) accept only the owner's dashboard: the machine owner, or a Shared Crew teammate
  (`is_owner_dashboard_request`). An app token is refused on all of them. The caller is checked first, so a caller
  that is not let in gets the same `403` for a real card id and an unknown one, and no store, transcript or chat is
  read for it. The Bot routes accept only an attested Bot chat (`_caller_thread`).
- **The answer is only a message.** It goes through the one chat send path, into the chat that opened the card.
  While that chat has an open approval, permission prompt or question it is queued for the next turn, never steered,
  and its row retires no question, so it can never answer one. A steer carries the owner's composer identity and
  nothing more, so the turn's approvals stay as they were; its row is not marked as typed by a person, and it does not
  release approvals a loop holds until the person is back. A turn of its own is a card's turn with no directive authority, as when the Bot is idle.
- **A plain page is drawn from an allow-list.** `CardPageText` (`website/src/decisionCards/CardPageText.tsx`)
  parses the page with `DOMParser`, whose document has no browsing context, so nothing in it loads or runs. It draws
  only the allowed elements. Any other node shows as its source text. A link shows its text and address as text,
  and is not clickable. No button inside the page can send.
- **A drawn page stands in a locked frame.** `CardFrame` (`website/src/decisionCards/CardFrame.tsx`) uses the sandboxed
  iframe that chat widgets and Dashboard pages use: its own opaque origin, no form, no popup, no navigation of the
  dashboard, and a content policy that admits only the frame's own scripts and `data:` images, so no script of the
  page runs and nothing is requested. The frame takes no press and no keyboard focus, so a drawn button or link does
  nothing. The check at open is the second lock and tells the Bot what would not draw.
- **A picture is an image.** `art` and the answer pictures are drawn as `<img>`, where an SVG runs no script and loads
  nothing. They are checked at open by stricter rules than a drawn page: no style, and no text in `art`. A raster image
  is one still of at most 2 million pixels.
- **A drawing holds a short list of shapes.** A few hundred bytes of SVG could otherwise stop the tab, and in WebKit
  the locked frame does not help, since the page in it is drawn by the dashboard's own process. So every SVG, in a page
  or a picture, holds only plain shapes, text, gradients, a limited number of dashes, and one pattern of one box or
  line (`src/kiro_crew/dashboard/decision_card_shapes.py`). What a shape names never names anything itself. Copies
  (`use`), markers, masks, clips and filters are refused, and the refusal says what to draw instead. The limits hold for one drawing. A page's own CSS can still ask for more than a browser draws
  quickly. In Chromium only the card's frame then waits; in WebKit the whole tab may.
- **A Bot cannot draw over the dashboard's parts.** The evidence stays inside its own box. The Bot's name, the title,
  the answers and the buttons are the dashboard's own elements. The `art` stands behind them, no point of it at
  more than one fifth, so it can neither hide them nor show words of its own that read as theirs.
- **Only a `checks` chart counts as checked.** The gateway checks every field of a chart and redacts every word in it,
  and the dashboard draws it with its own components. A Bot can draw a tick on its own page. That is the Bot's word,
  as its text is.
- **The store is hidden from sandboxed agent code.** The `decision-cards` directory is in
  `_CREW_HIDDEN_LEAVES` (`src/kiro_crew/sandbox_leaves.py`), in every sandbox mode. A Bot reaches its cards only
  through its tools. The records are still signed, so a record the gateway did not write is dropped on load.
- **Redaction.** Every Bot string is redacted at open, and a page that holds a credential once decoded is refused.

## Rollout

The feature is the `decision_cards` Feature Preview (Settings > Developer > Feature previews,
`dashboard.feature_previews.decision_cards`, in `src/kiro_crew/config/sections_dashboard.py`). It is off by default
and off in an LTS build.

Off means:

- every decision-card route, and a `POST /api/chat` with `origin: "decision_card"`, answers
  `404 decision_cards_preview_off` (`decision_cards_gate.py`) before the store is loaded;
- the store file is neither created, read nor written, and no settle runs;
- the store module is not imported at boot or on an ordinary chat send;
- the Bot's three tools are not listed;
- the tray loads nothing and draws nothing.

Cards stored before the switch went off stay in the file untouched and show again once it is back on. Turning the
switch on settles at once. A Bot chat whose runtime is already running sees the tools only after that runtime starts
again, because the engine reads a server's tool list when a chat's runtime starts.

## Backward compatibility

Every route, the `decision_card` origin and the three tools are new, and all are off by default. A Dashboard card's
send (`origin: "dashboard_card"`) is unchanged and still needs the per-Bot switch. `has_open_decision` and the
`waiting` fold do not count decision cards.

## Alternatives considered

1. **The `[OPTIONS: ...]` line.** It costs nothing to build, but the question lives only in one chat and scrolls
   away. A person with several Bots still has to open each chat to find it.
2. **The `ask_question` card.** It is shown well, but it blocks the Bot's turn until the person answers, and it also
   lives only in that chat. A decision card lets the Bot keep working, and the person answers when they have a
   moment.

## Open questions

1. **Approval cards.** Should a pending tool approval also show in the tray? This is later work under the same
   switch. It needs its own design, because an approval is not a message and must keep its own checks.
2. **Answering several cards at once.** A list view with one-tap or answer-all controls is later work. It must keep
   the rule that each answer reaches only its own Bot, exactly once.
