# Brief: pendulum-chaos

An example brief, ready to use: it needs no interview, so a coding agent can start building at once.

## Goal
A double-pendulum explorer that compares integrators against a high-precision reference and maps where motion turns chaotic.

## Who it is for
Someone trying a local agent setup: how well it handles physics and maths, and how good the visuals look.

## Must have
- Equations of motion for the double pendulum
- Integrators: Euler, RK4, and a symplectic one, compared against a tiny-step reference run
- Energy-drift measurement for each integrator
- A Lyapunov-exponent heat map over the (theta1, theta2) start angles
- Animated pendulum with a trace of the second bob

## Nice to have
- Two pendulums with a 1e-9 difference diverging side by side
- Export the heat map as PNG

## Not doing
- Frameworks, bundlers, npm packages, or anything that needs an install
- Network access or cloud models

## Constraints
Plain JavaScript (ES modules), no dependencies, no build step. Tests run with `node --test`. Visuals are an `index.html` using a canvas that opens straight from the folder. Local only. Every accuracy claim is a test against a known analytic or published value; never loosen one without asking.

## Done when
`node --test` passes; RK4 energy drift under 1e-6 for 10 s at step 1e-3; small-angle case matches the analytic period within 1%; the heat map shows a clear regular island and chaotic region.
