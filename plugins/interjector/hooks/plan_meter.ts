// Gnomonkit Interjector: records the plan's usage reading for every Gnomonkit reader.
//
// Hooks see no usage, and agents can't read the plan's percent. Claude Code tells a mod: after each turn,
// and whenever a limit window moves a whole point, `session.measure` carries `rateLimits` (five_hour,
// seven_day, each {kind, percentUsed, resetsAt}). This hands that reading to gk_planmeter.py, which merges
// it into ~/.gnomonkit/plan-meter.json under a lock (the newer reading per kind, never lower within one
// window). `gnomonkit usage`, the queue's plan ceiling and dispatch's limit-resume and usage-watch read it.
//
// It lives here and not in core because Claude Code refuses a hooks module from a plugin named `core`.
// It never blocks or changes anything: it observes, and a writer that can't run is silently skipped.
import type { Register } from 'claude-code'

// The interpreters tried, in order, until one runs the writer (exit 0); the one that worked is kept.
const PYTHONS = ['python', 'python3', 'py']

let python: string | undefined
let failed = false

export const register: Register = (on) => {
  on('session.measure', async ($, e, next) => {
    const result = await next(e)
    if (failed || !e.changed.includes('rateLimits') || e.rateLimits.length === 0) return result
    const script = `${$.plugin.root}/hooks/gk_planmeter.py`
    const stdin = JSON.stringify({ rateLimits: e.rateLimits, at: Date.now() })
    for (const exe of python ? [python] : PYTHONS) {
      try {
        const run = await $.process.run([exe, script], { stdin, timeoutMs: 10_000 })
        if (run.exitCode === 0) {
          python = exe
          return result
        }
      } catch {
        // this interpreter could not start; try the next one
      }
    }
    failed = !python      // no interpreter at all: stop trying for this session
    return result
  })
}
