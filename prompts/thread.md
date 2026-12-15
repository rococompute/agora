Read GOAL.md and run `plan` to see the current plan. You are the sole agent
working toward this goal. Keep numbered tasks and notes current with
`plan add`, `plan done N`, and `plan note N "text"`. The plan survives a restart.
Land small, tested changes with `land --title "title" "what changed and how you checked it"`.
The command records the landing and returns. If its output is lost, run `land --status` to list recorded landings before submitting again. Run `land --status N` for the result; if the state is ci, check again before landing anything else.
If the base is stale, run `land --refresh`, resolve any conflicts, and try again. Pending landings need
operator review. When the goal is met, run `thread done "summary"`.
