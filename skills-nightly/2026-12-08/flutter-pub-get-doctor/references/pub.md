# How pub explains a failure, and what the script does with it

## Reading the derivation

Pub uses the PubGrub algorithm. When it fails it prints the proof, one sentence per line:

```
Because A >=2.0.0 depends on C ^1.0.0 and B >=3.0.0 depends on C ^2.0.0, A >=2.0.0 is incompatible with B >=3.0.0.
So, because app depends on both A ^2.1.0 and B ^3.0.0, version solving failed.
```

- `X depends on Y c` - every version of X in that range needs Y within c.
- `every version of X from sdk` - X ships with Flutter; its requirement cannot change without
  changing Flutter.
- `X requires SDK version c` / `requires Flutter SDK version c` - X's environment constraint.
- `no versions of X match c` - none of the published versions fall in c (often part of a longer proof).
- `X doesn't exist (...)` - the package, path or git repository could not be found.
- `which doesn't match any versions` - the constraint names versions that were never published.
- `X is incompatible with Y`, `X requires Y`, `X is forbidden`, `X is required` - conclusions drawn from
  the previous lines. They are shown, not used for the conflict check.
- Lines starting `And because` continue the proof; `(1)` labels let later lines refer back.

The script collects every `depends on` requirement, groups them by target package, and reports the
pairs whose constraints do not overlap. `Note: intl is pinned to version 0.19.0 by
flutter_localizations from the flutter SDK.` counts as a requirement from the SDK.

## Constraint rules (Dart, not npm)

| Written | Means |
|---|---|
| `^1.2.3` | `>=1.2.3 <2.0.0` |
| `^0.18.1` | `>=0.18.1 <0.19.0` |
| `^0.0.3` | `>=0.0.3 <0.1.0` |
| `1.2.3` | exactly 1.2.3 |
| `any` or nothing | any version |
| `<2.0.0` | below 2.0.0, and no 2.0.0 pre-releases |

## Fix order the script recommends

1. **SDK pin vs your pubspec:** change your constraint to the pinned version (`^pinned`, or `any`).
2. **SDK pin vs a package:** hold that package below the version range that needs more than the SDK
   gives, or upgrade Flutter.
3. **Your pubspec vs a package:** raise your constraint if yours is older; otherwise upgrade the
   package (`flutter pub upgrade --major-versions <pkg>`) or lower yours. If you never import the
   package directly, delete it from pubspec.yaml.
4. **Package vs package:** upgrade the one on the older major; or hold the other below the range pub
   named.
5. **Last resort, `dependency_overrides`:** forces one version on every package. Builds may compile and
   then fail at runtime where a package relied on the other API. Remove overrides once fixed.

## Dart and Flutter versions

| Flutter (first release) | Dart |
|---|---|
| 3.10 | 3.0 |
| 3.13 | 3.1 |
| 3.16 | 3.2 |
| 3.19 | 3.3 |
| 3.22 | 3.4 |
| 3.24 | 3.5 |
| 3.27 | 3.6 |
| 3.29 | 3.7 |
| 3.32 | 3.8 |
| 3.35 | 3.9 |

Dart 3 runs only null-safe code: a pubspec with `sdk: '>=2.x <3.0.0'` must be migrated (the
`dart migrate` tool exists up to Dart 2.19) and then allow `>=3.0.0 <4.0.0`.

## pubspec.yaml checks

| Check | Severity | Why |
|---|---|---|
| No `environment: sdk:` | error | Pub refuses to resolve. |
| SDK lower bound below 2.12.0 | warning | Dart 3 refuses it. |
| `dependency_overrides` present | warning | Hides conflicts; often forgotten. |
| Same package in dependencies and dev_dependencies | warning | Misleading; conflicts if they differ. |
| Hosted dependency with no constraint / `any` | info | A later upgrade can jump a major. |
| Exact version pin | info | Leaves no room for patch releases others need. |
| Git dependency without `ref:` | info | Default branch moves under you. |

## Other failures

- `Got socket error`, `Failed host lookup`, `HandshakeException`, `CERTIFICATE_VERIFY_FAILED`:
  network, proxy or a TLS-intercepting proxy. Check `HTTPS_PROXY`, `PUB_HOSTED_URL`, the CA.
- `Git error`: run the git command shown by hand; usually authentication or a missing ref.
- `Error on line N, column M of pubspec.yaml`: YAML syntax, usually indentation or tabs.
- Private hosted packages: `hosted: <url>` plus `version:`, and `dart pub token add <url>`.
