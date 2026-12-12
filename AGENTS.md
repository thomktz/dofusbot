# Working on Dofus Agent

## Fix the mechanism

- Start from the first bad decision or missing observation in the recording. Trace the game event through decoding, runner state, planning, native input, and confirmation. Identify which part of that chain made the wrong assumption.
- Fix the shared code that owns the failure. Ask what would happen with a different quest, NPC, room, item, or map. Use the incident as a replay fixture and exercise a second scenario with different game data when the same failure can recur elsewhere.
- Put game-specific facts in their source of truth. Use the live journal, installed assets, and the active guide. Keep quest-specific knowledge in guide data, with its source and scope, when the game or guide actually defines an exception.
- Report the first bad decision, which shared behavior changed, and what the tests or live replay verified. Say which parts still need live verification.

**Anti-patterns**

- Adding a quest ID, NPC name, reply ID, coordinate, or vocabulary list to runner code because it matches the latest failure.
- Changing a timeout, retry count, error message, or skip rule when the failure started with a wrong target or missing observation.
- Fixing the live session by manually playing the step and calling the runner fixed. Use recordings to diagnose and let the runner demonstrate the result.
- Treating a screenshot, a guide hint, an OCR match, or a dispatched click as confirmation of the resulting game state.

## Use deterministic execution and grounded LLM decisions

- Use the deterministic runner for verified routes, routine movement, known replies, and actions with explicit prerequisites and acknowledgements. Keep the LLM available for ambiguity, recovery, and goal-level planning.
- For an ambiguous decision, give the LLM the immediate unfinished objective, the applicable guide instructions, the live candidates with their actual IDs and text, relevant game facts, and recent confirmed attempts. For dialogue, include the NPC's question, the available replies, and what earlier replies actually did. Ask the model to compare the choices against the evidence before emitting a structured action.
- Check the proposal against the current account, objective, map, and dialogue stage before dispatch. Preserve explicit guide constraints and check conditions against observed values. When a fact is missing, seek an observation that can resolve it. Keep uncertainty distinct from evidence that the conversation or route is wrong.
- Record outcomes at the right level. A reply can advance the conversation before the quest updates. Remember which reply led to which stage and distinguish that from an inconclusive click, an intentional fight, or a failed branch. Use that evidence on the next attempt.
- Verify completion from the game. If the runner's conversation is finished and remains open, close it and wait for confirmation before handing off to another objective or marking the run done.

**Anti-patterns**

- Sending the model a quest title and a pile of guide text without the current question, live choices, or confirmed progress.
- Choosing the first reply, any sole reply, or a quoted phrase without checking its meaning in context. A guide can name an answer as something to avoid or make it conditional on a live value.
- Repeating a failed action after identical observations, closing a relevant dialogue just because its answer is uncertain, or sending later inputs behind an open modal.
- Calling the model for routine map hops or already verified actions just because the goal originated in natural language.

## Verify recovery and handoffs

- On an unconfirmed action, inspect what changed, retry when the evidence supports it, and replan or recover when a popup, fight, moved target, or stale state took ownership. Capture the original failure before recovery so it can be replayed.
- Keep narration tied to facts. Show what the runner is doing or waiting for, and distinguish an LLM call from deterministic work. A queued action is an attempt. A later receipt establishes its outcome.
- During live testing, honor the user's instructions about when to restart, resume, or leave the game alone. If the user asks for monitoring, check actual progress and investigate stalls within the authorized run.
