# Figma prompting notes (researched 2026-12-09)

For Viraj. Goal: write the best possible prompt for a ProjectBuilder redesign, under 2,000 characters.

## 1. Limits

- **No official character limit for a typed prompt was found** in Figma's help center or developer docs. The only documented number is 50,000 characters for a prompt prefilled through a Make URL ([Make prompt via URL](https://developers.figma.com/docs/code/make-prompt-via-url/)). Your 2,000 limit is therefore the one you saw in the tool; treat it as hard and count with Python.
- Make: up to **3 attachments per message**; a Make project file over **1 MB** shows "Project too large"; oversized pasted frames are converted to images or rejected with "Try again, with fewer inputs" ([Troubleshoot Make](https://help.figma.com/hc/en-us/articles/31304610458647)).
- Credits, not length, are the practical cap: every Make prompt spends AI credits, and long chat history makes each later prompt dearer. Clear chat context or duplicate the file for a clean history ([Optimizing AI credits](https://help.figma.com/hc/articles/40097793879191)).
- First Draft: no length or attachment limit stated ([Use First Draft](https://help.figma.com/hc/en-us/articles/23955143044247)). Since 20 May 2026 the "Figma agent" is becoming its entry point (beta, gradual rollout).
- Past the limits: the input is refused, truncated or turned into images (Make attachments). Community reports say very long prompts make Make skip details. I could not confirm in docs what a typed prompt over 2,000 does; test by pasting and watching the counter.

## 2. Best practices (with sources)

1. **Front-load the first prompt**: it sets direction for everything after, and many fix-up prompts cost more than one good start ([8 tips](https://www.figma.com/blog/8-ways-to-build-with-figma-make/), [credits article](https://help.figma.com/hc/articles/40097793879191)).
2. **Use Task / Context / Elements / Behaviour / Constraints** (Figma's "TC-EBC"): task = what, context = why and for whom, constraints = guardrails ([designer framework](https://www.figma.com/blog/designer-framework-for-better-ai-prompts/)). Terse labelled lines beat prose.
3. **Be specific, name real elements**: concrete lists leave fewer assumptions, so fewer unwanted features ([Create a Make file](https://help.figma.com/hc/en-us/articles/31304485164695-Create-a-Figma-Make-file)).
4. **Say desktop and full-screen**: Figma states desktop and full-screen output works best; mobile is still improving. Common layouts give the best one-shot results, novel ones need more prompting.
5. **Attach a frame or reference, and say whether it is a 1:1 build or style reference only.** Frames beat screenshots (structured data, exact colours). Attach one or two at a time, auto layout and clean layer names help.
6. **Concrete iteration wording**: "add 16px between these buttons", not "align better". For a revision, add a Constraints line of what must not change.
7. **Small scope per prompt, then refine on the canvas** (point and edit, annotations) instead of re-prompting ([AI design prompts](https://www.figma.com/resource-library/ai-design-prompts/)). Point and edit only works with Tailwind and shadcn/ui output.
8. **Plan mode** (paid) writes a plan.md before code; cheaper than a rebuild for complex tasks. `guidelines.md` is read on every prompt, so put standing rules there, not in each prompt.
9. **Cut filler**: "please", "maybe", "just" add ambiguity; trim context to what the model needs.

## 3. Pitfalls

- Vague style words ("polished", "calm", "modern", "clean") give average, generic output. Replace with checkable choices (neutral greys, one accent, one font, 8 px grid).
- Describing every visual detail up front, or asking for many screens at once. One screen or state per prompt.
- Restating context already attached (frame, guidelines, kit): wastes credits.
- Pasting API keys or personal data. Pasting a Figma file URL (rejected; paste a frame).
- Many adjustments in one long chat: output drifts. Clear context, or restart with a better first prompt.
- First Draft ignores your own design system and drifts to stock patterns; Figma pulled the earlier Make Designs after outputs copied existing apps ([retrospective](https://www.figma.com/blog/inside-figma-a-retrospective-on-make-designs/)).

## 4. Make or First Draft for one dense desktop screen?

My judgement from the docs (Figma does not compare them directly):

- **First Draft** builds an editable Figma Design layout from Figma's component libraries, tuned to common website and app patterns (checkout, marketing site). A dense, custom tool UI with a 3D viewer is off-pattern, so expect a generic dashboard. Use it only for quick layout ideas; you can then edit by hand. Prompt it with a short pattern sentence: "Desktop web app: left project panel, central 3D viewer, right review panel".
- **Make** (code-backed prototype) fits better for this screen: desktop works best, you can state behaviour (collapse panels, live status), and it can output HTML/React you compare with your plain HTML. Prompt it with the TC-EBC lines, list elements exactly, and build in steps (layout first, then collapse behaviour, then states). Your own rule says design in Figma first; if you want a Figma Design file rather than code, use First Draft or paste a Make result's screenshot as a reference.
- Recommendation: Make, one frame at a time, then refine by point and edit.

## 5. Review of the current prompt (`projectbuilder-ui-prompt.md`, 1,816 characters)

Good: users, problems, needs and constraints are all present; "status never by colour alone" and "plain HTML, three.js" are good constraints.

Suggestions:
1. **Replace "polished and calm, like a modern design tool"** with concrete style constraints (greys, one accent, one font, 8 px grid).
2. **Name the screen state.** "A screen" is vague; pick "step 4 waiting for review", and ask for a second frame with panels collapsed. Otherwise the long element list will be crammed in unprioritised.
3. **Restructure into labelled lines** (Task, Context, Elements, Behaviour, Constraints).
4. **Make "How it looks now" an element list, not a description.** Prose about the old layout invites Figma to copy it. Keep the content inventory, drop "three plain columns".
5. **Drop the closing "Propose a clearer layout, hierarchy and visual style."** It is filler; the Task line already says it. Say instead that the viewer must stay dominant.
6. **Ask the live-state example in concrete text** ("Now: Importing panels, 1 min 12 s") so Figma designs it as a real component.
7. You said you leave design decisions to Figma: the improved version still does not prescribe a layout, only content, states and guardrails.
8. Attach a screenshot of the current app (one image, style/content reference, not 1:1) so the prompt text can stay short.

## 6. Improved prompt

Counted with Python, including spaces and newlines.

```
Task: One 1440x900 desktop screen of ProjectBuilder, a local web tool, in the state "step 4 (sun path and yearly yield) waiting for review". Show the right panel both open and, as a second frame, both side panels collapsed.

Context: Architects and a BIPV solar partner at an Indian architecture firm upload a CAD drawing and a prompt. An AI agent runs five steps (clean drawing, 3D model, import panels, sun path and yield, costing) and stops after each for human review. Steps take minutes and users cannot tell if anything is happening. They must judge each result fast, see what the agent did and its cost, and correct it by typing a fix request. Sometimes the agent asks a question and waits.

Elements: Left panel: project list, New project form (name, drawing, prompt), panels-file upload. Centre: 3D viewer (colour mode, day and time sliders, sun path dome, legend) filling most of the space. Right panel: project name with Rename and Delete; five-step list with status chips (pending, running, waiting for you, at review, approved, stale, failed); live "Now: Importing panels, 1 min 12 s"; "What it did" list; review (summary, cost, metrics, problems, monthly kWh bar chart, tables, files); agent question with answer box; Approve, Re-run, fix request box. Header: AI model, cost so far. Tabs: Project, Lessons. Warning banner slot.

Behaviour: Both side panels collapse to a thin edge and pull back out.

Constraints: Light theme, calm neutral greys, one accent colour, one sans-serif font, 8 px grid. Status always icon plus text, never colour alone. Must be buildable in plain HTML with three.js. Keep the viewer dominant; do not restyle it as a dashboard of cards.
```

Length: 1677 characters (limit 2,000). Em dashes: none.

Attach with it: one screenshot of the current app, marked as content and style reference only.
