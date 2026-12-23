# Design principles

Six rules for everything of Web Export that a person looks at: the node, panel, shelf, menu, messages and exported page. Each has a test that can fail. When a change fails one, change the design or change the rule here, in the same commit.

## Start here

**Who is it for?** Two people who never meet. An artist with a finished stage, short of time, who needs to know if it will hold up on the web. And whoever opens the page, who has no Houdini and only wants to see the work.

**What is it for?** One question for the first: *is it safe to send, and if not, what do I fix?* Nothing for the second but the picture.

## The rules

### 1. Speak for the person who isn't in the room

Words come from the artist's scene, never from our code.

**Test:** no key such as `materialx_no_uv`, no port, no verdict in capitals, in anything the artist reads first. The full report and the JSON are for the pipeline and are exempt.

### 2. Every part answers "why is this here?"

If a control has a good default, it can wait behind a fold. If two things do one job, one goes.

**Test:** one entry in the TAB menu. One name for each action, wherever it appears: Check, Export, Preview, Add Web Export Node (Add Node on the shelf, where space is short). Nothing needs a scroll before the first button.

### 3. The answer first, then layers

One line says where you stand. Under it is the list. Under that is the full report. You stop as soon as you know enough.

**Test:** cover everything but the headline, or the node's Status line. You still know what to do next.

### 4. The work is the picture

The tool stands back. In Houdini it uses Houdini's greys. On the page, the render is the page.

**Test:** the page has no box, border or colour of ours over the render. Words stay readable on a pure white sky (4.5:1 or better).

### 5. Colour and marks are instruments

Red stops an export. Amber changes the look. Nothing else is coloured, and each has its own shape, so colour is never the only signal.

**Test:** view it in greyscale. Every mark still reads. The one exception is the red part of each shelf icon, which is the project's own mark.

### 6. Say what you don't know

A format that said nothing about a problem has not said "kept". An answer has a time on it, because the stage can change afterwards.

**Test:** no "OK", "kept" or green tick unless something was compared.

## Where they pull apart

- **4 against 6, on the page.** The page is the finished piece, so it does not say that it differs from the render. The panel tells the artist, who tells the client. Decided on 2026-12-23.
- **3 against 4, on the node.** An error is the loudest answer, but it empties the viewport and hides the stage that needs fixing. The node warns, and the picture stays. Decided on 2026-12-23.
