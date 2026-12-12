# Brief: fractal-zoom

An example brief, ready to use: it needs no interview, so a coding agent can start building at once.

## Goal
A fast Mandelbrot and Julia explorer with deep zoom, whose correctness and speed are measured.

## Who it is for
Someone trying a local agent setup: how well it handles physics and maths, and how good the visuals look.

## Must have
- Escape-time iteration with smooth colouring
- Interactive pan and zoom with the mouse
- Julia sets from a click on the Mandelbrot set
- Perturbation or arbitrary-precision approach so the zoom stays correct past the point where plain doubles blur (about 1e-13 wide)
- A benchmark script reporting pixels per second

## Nice to have
- Web Workers for parallel rows
- Saved bookmarks of nice locations

## Not doing
- Frameworks, bundlers, npm packages, or anything that needs an install
- Network access or cloud models

## Constraints
Plain JavaScript (ES modules), no dependencies, no build step. Tests run with `node --test`. Visuals are an `index.html` using a canvas that opens straight from the folder. Local only. Every accuracy claim is a test against a known analytic or published value; never loosen one without asking.

## Done when
`node --test` passes; known points behave correctly (0 and -1 never escape, 1 escapes after a known count, the period-2 bulb centre -1 is inside); a zoom to a width of 1e-20 renders a sharp image; the benchmark runs and its result is written to docs/BENCHMARK.md.
