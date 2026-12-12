# Brief: fluid-solver

An example brief, ready to use: it needs no interview, so a coding agent can start building at once.

## Goal
A 2D incompressible fluid solver (Stable Fluids style) with smoke visuals, validated on a known benchmark.

## Who it is for
Someone trying a local agent setup: how well it handles physics and maths, and how good the visuals look.

## Must have
- Grid solver: advection, diffusion, pressure projection
- Divergence measured after each projection and kept near zero
- Lid-driven cavity at Re=100 compared with the Ghia et al. (1982) centreline velocities
- Interactive smoke: drag the mouse to add dye and velocity
- A vector-field overlay toggle

## Nice to have
- Obstacles drawn with the mouse
- Vorticity colouring

## Not doing
- Frameworks, bundlers, npm packages, or anything that needs an install
- Network access or cloud models

## Constraints
Plain JavaScript (ES modules), no dependencies, no build step. Tests run with `node --test`. Visuals are an `index.html` using a canvas that opens straight from the folder. Local only. Every accuracy claim is a test against a known analytic or published value; never loosen one without asking.

## Done when
`node --test` passes; after projection max divergence is under 1e-4 of the typical velocity gradient; the cavity centreline velocities match the Ghia table within 5% at 64x64 or finer; smoke is interactive at 30+ fps on a 128x128 grid.
