# Crash types and fixes

## Swift runtime traps (EXC_BREAKPOINT / SIGTRAP)

Swift stops the app on purpose when code breaks a rule. The message is in the
report's Application Specific Information (`asi` in .ips):

| Message | Cause | Fix |
|---|---|---|
| Unexpectedly found nil while unwrapping an Optional value | `!`, `as!` result, IBOutlet not connected, implicitly unwrapped optional | `guard let`/`if let`; find why it was nil |
| Index out of range | Array read past `count`, often after the array changed (reload, another thread) | Check `indices.contains(i)`; keep the array on one queue |
| Could not cast value of type 'X' to 'Y' | `as!` with the wrong type (JSON gave NSNull or a number) | `as?` and handle the other case; decode with Codable |
| Arithmetic overflow / Division by zero | Int overflow, divide by 0 | Check inputs; `&+` only when wrapping is intended |
| Fatal error: ... | `fatalError`, `precondition`, `try!` | The message names the condition |

No message? Read the top app frame for one of these.

## Uncaught Objective-C exceptions (EXC_CRASH / SIGABRT + Last Exception Backtrace)

| Reason | Fix |
|---|---|
| unrecognized selector sent to instance | Wrong object type at the call site, or a freed object (Zombie Objects) |
| Invalid update: invalid number of rows/items | Change the data source and call insert/delete in the same batch on the main thread; diffable data sources avoid it |
| Collection was mutated while being enumerated | Enumerate a copy; confine the collection to one queue |
| index N beyond bounds | Check count |
| ...must be used from main thread only / layout engine from a background thread | Move UI work to the main thread (`@MainActor`) |
| not key value coding-compliant for the key X | A broken IBOutlet connection in a storyboard/xib |

The *Last Exception Backtrace* shows where it was thrown; the crashed thread only
shows `abort()`.

## EXC_BAD_ACCESS (SIGSEGV / SIGBUS)

- Address near 0 (`0x0`–`0xffff`): nil/NULL dereference, usually C, C++ or unsafe
  pointers.
- `objc_msgSend`, `objc_release` or `swift_release` on top, or "possible pointer
  authentication failure": an object used after it was freed. Usual suspects:
  `unowned` references, delegates and observers that outlive their owner,
  `Unmanaged`, and data races. Turn on Zombie Objects, Address Sanitizer and
  Thread Sanitizer.
- The same frames repeated hundreds of times: stack overflow from recursion.

## Termination codes

| Code | Meaning | Fix |
|---|---|---|
| 0x8badf00d | Watchdog: launch, resume or a system event took too long (about 20 s at launch) | Nothing slow on the main thread: no synchronous network, disk, database or semaphore waits; defer work after launch |
| 0xdead10cc | Suspended while holding a file or SQLite lock in a shared container | Finish writes before backgrounding; `beginBackgroundTask`; close transactions |
| 0xc00010ff | Thermal | Reduce sustained CPU/GPU load |
| 0xdeadfa11 | User force-quit | Not a crash |
| 0xbaadca11 | VoIP push not reported to CallKit | Report every PushKit VoIP push as a call |

## Other

- **EXC_RESOURCE**: CPU time, memory or wakeups over the system limit.
- **EXC_GUARD**: a guarded file descriptor (often SQLite's) closed by other code.
- **SIGABRT without an exception**: an assertion, a C++ exception, or heap corruption
  ("malloc: *** error"): Address Sanitizer.
- **Jetsam report** (bug_type 298): killed for memory. Profile with Instruments
  (Allocations, Leaks); size image caches to the screen; stream large files.
