# Single-window shell

The Electron entry point is `desktop-shell/main.cjs`. The policy and menu tests run with `node --test desktop-shell/policy.test.cjs desktop-shell/menu.test.cjs` from this directory. Use the checked-in lockfile for an isolated build. The shell must launch its own worker with the original application assets. Never point it at another user's working directory.
