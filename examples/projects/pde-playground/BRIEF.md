# Brief: pde-playground

An example brief, ready to use: it needs no interview, so a coding agent can start building at once.

## Goal
A heat and wave equation playground with 3D surface animation, where every numerical scheme's error is measured against exact solutions.

## Who it is for
Someone trying a local agent setup: how well it handles physics and maths, and how good the visuals look.

## Must have
- 1D and 2D heat equation: explicit and Crank-Nicolson schemes
- 1D and 2D wave equation: leapfrog scheme
- Measured error versus exact (separable) solutions, and the observed order of accuracy
- Stability: show the explicit heat scheme blowing up above its limit (dt <= dx^2/2 in 1D) as a test
- A 3D-looking surface animation on a canvas, with sliders for the parameters

## Nice to have
- Click to add a heat source or a wave pulse
- Colour map for the height

## Not doing
- Frameworks, bundlers, npm packages, or anything that needs an install
- Network access or cloud models

## Constraints
Plain JavaScript (ES modules), no dependencies, no build step. Tests run with `node --test`. Visuals are an `index.html` using a canvas that opens straight from the folder. Local only. Every accuracy claim is a test against a known analytic or published value; never loosen one without asking.

## Done when
`node --test` passes; observed order is 2 in space for all schemes within 10%; heat decay rate matches exp(-pi^2 t) for the first mode within 1%; the page animates a wave and a heat surface smoothly.
