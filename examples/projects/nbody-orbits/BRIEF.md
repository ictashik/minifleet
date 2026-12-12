# Brief: nbody-orbits

An example brief, ready to use: it needs no interview, so a coding agent can start building at once.

## Goal
An N-body gravity simulator with live orbit visuals, whose accuracy is measured, not assumed.

## Who it is for
Someone trying a local agent setup: how well it handles physics and maths, and how good the visuals look.

## Must have
- Velocity-Verlet (symplectic) and RK4 integrators, selectable
- Conserved quantities tracked live: total energy, momentum, angular momentum
- Presets: two-body Kepler orbit, Sun-Earth-Moon style system, the figure-8 three-body orbit, a random 50-body cluster
- A convergence test showing each integrator's error order when the step is halved

## Nice to have
- Barnes-Hut tree for 1000+ bodies
- Trails fading with age and a zoom/pan camera

## Not doing
- Frameworks, bundlers, npm packages, or anything that needs an install
- Network access or cloud models

## Constraints
Plain JavaScript (ES modules), no dependencies, no build step. Tests run with `node --test`. Visuals are an `index.html` using a canvas that opens straight from the folder. Local only. Every accuracy claim is a test against a known analytic or published value; never loosen one without asking.

## Done when
`node --test` passes; Kepler orbit energy drift under 1e-6 over 100 periods with Verlet; the figure-8 returns to its start within 1e-3 after one period; the page shows trails plus a live energy-error graph.
