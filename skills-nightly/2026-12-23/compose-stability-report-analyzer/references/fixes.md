# Fixes for each cause

## Contents

- Strong skipping decides the approach
- Read-only collections (List, Set, Map)
- Class with var properties
- Mutable types
- Library types and the stability config file
- Class outside these reports
- State holder or stream passed down
- Promises to check
- New objects at the call site
- Reports on Kotlin 1.9 and older

## Strong skipping decides the approach

| | Stable parameter | Unstable parameter |
|---|---|---|
| Strong skipping on | compared with `equals()` | compared with `===` |
| Strong skipping off | compared with `equals()` | composable never skips |

It is on by default since Kotlin 2.0.20. If the report says "off", look for a
`featureFlags` or `enableStrongSkippingMode` line in the Gradle files, or an older
Kotlin version. Fix every class listed under "Stale UI risk" before turning it on.

Making a type stable is not free. A stable list is compared element by element each time
the caller recomposes. For a long list, keeping the same instance is cheaper.

## Read-only collections (List, Set, Map)

`List` is an interface, so the compiler cannot rule out a `MutableList` behind it.

Strong skipping on: keep the type and keep the instance.

```kotlin
val visible = remember(items, query) { items.filter { query in it.name } }
MenuList(visible)
```

Strong skipping off, or when equal lists arrive as new objects all the time:

```kotlin
// implementation("org.jetbrains.kotlinx:kotlinx-collections-immutable:<version>")
data class CartUiState(val items: ImmutableList<MenuItem>)
CartUiState(items = result.toImmutableList())
```

The element type counts too: `ImmutableList<MenuItem>` is only stable when `MenuItem`
is. The same goes for `kotlin.collections.List` in the config file. The report lists
the element type's causes next to the list.

## Class with var properties

```kotlin
// before: changed in place, Compose is not told
data class FilterUiState(var query: String)
// after
data class FilterUiState(val query: String)
state = state.copy(query = text)
```

If the object has to stay mutable, use Compose state:

```kotlin
@Stable
class FilterState { var query by mutableStateOf("") }
```

## Mutable types

`MutableList`, `ArrayList`, arrays, `Date`, `Calendar`, `Bundle`, `Bitmap`. Pass a copy
(`toList()`, `toImmutableList()`), or an immutable type such as `Instant`. For a list
that the UI edits, use `mutableStateListOf`. Never list these in the config file: the
composable would skip while the content changes.

## Library types and the stability config file

One full class name per line, `//` for comments, `*` for one package level, `**` for all
levels below. Partial names such as `*Model` do not work.

```
// compose-stability.conf
java.time.LocalDate
java.math.BigDecimal
```

```kotlin
composeCompiler {
    stabilityConfigurationFiles.add(
        rootProject.layout.projectDirectory.file("compose-stability.conf")
    )
}
```

Early Kotlin 2.0 releases use `stabilityConfigurationFile = ...` instead. Add the block
to every UI module, because each module compiles on its own. Check your imports:
`LocalDate` can also be `kotlinx.datetime.LocalDate`.

An entry is a promise. List only types whose properties never change.

## Class outside these reports

The class lives in a module without the Compose compiler (often `domain` or `data`), or
in a library. In order of preference:

1. Map it to a small UI model in the UI module.
2. List it in the config file, if all its properties are `val` and immutable.
3. Apply the Compose compiler plugin to its module. That module then also needs the
   Compose runtime dependency.

If the module does use the plugin, pass its report folder to the script as well.

## State holder or stream passed down

Pass values and lambdas, not the ViewModel, repository or `Flow`:

```kotlin
val state by viewModel.state.collectAsStateWithLifecycle()
MenuScreen(state = state, onAdd = viewModel::add)
```

## Promises to check

`@Immutable` and `@Stable` switch the compiler's own check off. The class listed has a
`var` without Compose state, or a mutable type. Remove the annotation, or make the class
keep the promise. A private `var` that never affects what the UI reads is fine.

## New objects at the call site

```kotlin
// before: a new list each time the caller recomposes
MenuList(state.items.filter { it.open })
// after, in the ViewModel
val open = items.map { list -> list.filter { it.open } }
// or in the composable
MenuList(remember(state.items) { state.items.filter { it.open } })
```

Every value the calculation reads must be a key of `remember`.

## Reports on Kotlin 1.9 and older

```kotlin
val out = layout.buildDirectory.dir("compose_compiler").get().asFile.absolutePath
val plugin = "plugin:androidx.compose.compiler.plugins.kotlin"
kotlinOptions {
    freeCompilerArgs += listOf(
        "-P", "$plugin:reportsDestination=$out",
        "-P", "$plugin:metricsDestination=$out"
    )
}
```
