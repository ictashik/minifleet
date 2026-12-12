# Example projects: measure how good your setup is

Five small projects, each with a brief and a plan of six milestones, and each ends in numbers a test can check: an orbit that
conserves energy, an integrator whose error shrinks at the right rate, a solver that matches a published benchmark. Because the
check is a known analytic or published value, you can compare setups (models, machines, a router or not) without arguing about
whether the result is "good".

| Project | What it checks | What you see |
|---|---|---|
| [`nbody-orbits`](projects/nbody-orbits) | energy and momentum conservation, integrator convergence, a figure-8 orbit | orbit trails and a live energy-error graph |
| [`pendulum-chaos`](projects/pendulum-chaos) | integrator error against a reference run, a Lyapunov exponent | a chaos heat map and an animated pendulum |
| [`fluid-solver`](projects/fluid-solver) | divergence near zero, a lid-driven cavity against the Ghia et al. (1982) table | interactive smoke and a vector field |
| [`fractal-zoom`](projects/fractal-zoom) | membership of known points, a deep zoom past double precision, a speed benchmark | a Mandelbrot and Julia explorer |
| [`pde-playground`](projects/pde-playground) | observed order of accuracy, an explicit scheme's stability limit, exact solutions | a 3D surface animation |

All five use plain JavaScript with no installs: tests run with `node --test` and the visuals are an `index.html` that opens from the
folder. Nothing leaves your machines.

## Use one

```bash
minifleet new nbody-orbits
cp examples/projects/nbody-orbits/BRIEF.md ~/projects/nbody-orbits/docs/BRIEF.md
cp examples/projects/nbody-orbits/PROGRESS.md ~/projects/nbody-orbits/PROGRESS.md
cd ~/projects/nbody-orbits && opencode
> Read AGENTS.md and PROGRESS.md and continue.
```

The brief and plan are already written, so the agent starts on milestone 1 without an interview. Say `continue` at the start of
each later session.

## Run several at once

The point of the router is several agents at once. Start all five in separate terminals and watch the router's sidebar in the
monitor: main agents queue for the big machine's slots, and helpers go to the Macs first. Afterwards, `minifleet replay` on the
servers' logs shows how the load split between reading and writing, and how many answers ran past your output limit.

## Compare setups

For each project record the milestone reached, the tests passing (`node --test`), the commits, the wall-clock time, and whether
any test was loosened (the briefs forbid it, so check `git log -p` on the tests). The same project run on a different model or
machine is a fair comparison; two different projects are not.
