# Two small tools

Two self-contained things I built because the existing options were heavier than the job.

---

## 1. PDF Template Generator — turn a layout into a clean A4 PDF

**[Open the generator](https://gem3match-dev.github.io/match3-canvas-engine/pdf-generator-landing.html)** · **[Download the ZIP](https://gem3match-dev.github.io/match3-canvas-engine/pdf-template-generator-v1.zip)** (42 KB)

A single 14 KB HTML file. Fill the form on the left, watch the A4 page update on the right, click Export, save as PDF. Invoices, quotes, receipts, delivery notes — anything with a header, line items and a total.

- **Exact A4 geometry.** 794 x 1123 px at 96 dpi — precisely 210 x 297 mm.
- **No layout drift.** Word tables reflow when a description runs long; here the columns are fixed and amounts stay right-aligned.
- **One file, zero dependencies.** Runs offline in any modern browser. No install, no account.
- **Nothing leaves your machine.** Client names, addresses and prices stay local. No upload, no tracking.
- **You own the source.** Plain HTML, CSS and JavaScript, commented.

The ZIP contains the generator, a README (how to swap in your logo image, change the accent colour, what to do about multi-page invoices) and a sample PDF.

Not sure? The landing page has screenshots and an honest note about what the tool does NOT do.

---

## 2. Match3 Canvas Engine — a hand-written 2D match-3 engine

**[Play it](https://gem3match-dev.github.io/match3-canvas-engine/play.html)** · MIT licensed

Pure Canvas 2D. No game engine, no third-party libraries, no image assets — every gem is drawn by code. 1,430 lines, 21.5 KB total, 61 automated tests passing.

    node test_engine.js         # 51 passed
    node test_game_headless.js  # 10 passed, 825 frames

The logic and the rendering are fully decoupled, so Match3Module drops into any project without a build step.

Three bugs worth knowing about if you build a match-3 — the _hasPossibleMove() that forgets to swap back, the shuffle that produces another dead board, and gem types compared by raw RGB distance:

- [The three pitfalls of match-3](https://gem3match-dev.github.io/match3-canvas-engine/three-pitfalls.html)
- [Canvas 2D performance notes](https://gem3match-dev.github.io/match3-canvas-engine/canvas-performance.html)
- [Publishing to WeChat Mini Games](https://gem3match-dev.github.io/match3-canvas-engine/wechat-minigame.html)

---

## Licence

MIT. Use either one for anything, commercial or not. Modify it, ship it inside your own product, no attribution required.
