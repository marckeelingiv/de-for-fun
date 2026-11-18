# Run from the DE for Fun checkout; Studio is an explicit setup path, not a sibling assumption.
default:
    @just --list

# Freeze all running Docker containers on this host, including unrelated stacks; retain all data.
docker-pause:
    docker ps --filter status=running --quiet | xargs --no-run-if-empty docker pause

# Start/reuse the historical demo, check readiness, then open its tabs (never rebuild existing data).
lesson:
    uv run --offline --no-sync python -m scripts.lesson start

# Gracefully stop only processes recorded by lesson; retain cluster, data and unrelated services.
lesson-stop:
    uv run --offline --no-sync python -m scripts.lesson stop

# Explicit fresh isolated historical-demo serving build. Never overwrites the previous release.
lesson-rebuild:
    uv run --offline --no-sync python -m scripts.lesson rebuild

# One-time explicit local paths, stored privately outside Git.
lesson-setup studio snapshot manifest:
    uv run --offline --no-sync python -m scripts.lesson setup --studio {{quote(studio)}} --snapshot {{quote(snapshot)}} --manifest {{quote(manifest)}}

# After human first login, securely enter a personal API key without echo/argv.
lesson-key:
    uv run --offline --no-sync python -m scripts.lesson key

# Read-only release checks, without starting/stopping services or opening a browser.
lesson-check:
    uv run --offline --no-sync python -m scripts.lesson check

lesson-test:
    uv run --offline --no-sync python -m unittest src.test_lesson src.test_lightdash_commands -v
