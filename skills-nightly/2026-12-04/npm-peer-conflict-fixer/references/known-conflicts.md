# Known peer conflicts

| Package | Conflict | Fix |
|---|---|---|
| react-beautiful-dnd | Peer react ^16.8.5 \|\| ^17, project on React 18/19 | Unmaintained. Replace with `@hello-pangea/dnd` (same API, change imports). |
| @testing-library/react-hooks | Peer react / @types/react 16-17 | `renderHook` is in `@testing-library/react` 13.1+. Uninstall react-hooks and update imports. |
| enzyme-adapter-react-16 / unofficial 17 adapters | React 17/18 | Enzyme has no official adapter for 17+. Migrate tests to React Testing Library. |
| react-scripts 5 | Peer typescript ^3.2.1 \|\| ^4 | CRA is no longer developed. Keep TypeScript 4.9, or move to Vite. |
| ESLint plugins | Peer eslint ^8, project on eslint 9 | Upgrade the plugin to a version that lists ^9 (most did), or stay on eslint 8 until it does. ESLint 9 uses flat config (`eslint.config.js`). |

## Overrides

npm (8.3+), scoped to one package, using the root project's version:

```json
{
  "overrides": {
    "react-beautiful-dnd": { "react": "$react", "react-dom": "$react-dom" }
  }
}
```

The `$name` form only works for packages listed in the root package.json; otherwise
write the version.

pnpm (package.json):

```json
{
  "pnpm": {
    "peerDependencyRules": {
      "allowedVersions": { "react-beautiful-dnd>react": "18", "react-beautiful-dnd>react-dom": "18" }
    }
  }
}
```

yarn berry (.yarnrc.yml):

```yaml
packageExtensions:
  "react-beautiful-dnd@*":
    peerDependencies:
      react: "*"
      react-dom: "*"
```

## Why not --legacy-peer-deps

It makes npm behave like npm 6 and ignore every peer dependency: no warning when a
future upgrade breaks a real requirement. If it must be used, put it in `.npmrc`
(`legacy-peer-deps=true`) so local installs and CI resolve the same tree, and add a
note saying why.
