# Android native crash reference

## Reading a tombstone

```
Build fingerprint: 'brand/product/device:14/BUILD_ID/...'     device and Android release
ABI: 'arm64'                                                  arm = 32-bit process
Process uptime: 37s                                           a few seconds = startup crash
pid: 21544, tid: 21731, name: Thread-7  >>> com.app <<<       crashing thread and process
signal 11 (SIGSEGV), code 1 (SEGV_MAPERR), fault addr 0x18
Cause: null pointer dereference                               Android's own diagnosis (Android 10+)
Abort message: '...'                                          text passed to abort(), the best clue
backtrace:
  #00 pc 0000000000023e54  /data/app/.../lib/arm64/libfoo.so (func+24) (BuildId: ...)
```

The crashing thread comes first. Later sections (`--- --- ---`) are other threads; `memory map` lists
what was loaded. Frames from `/data/app/...` are the app's; `/system`, `/apex`, `/vendor` are the
system's; `!libname.so` inside an APK path means the library was loaded straight from the APK.

## Signals and codes

| Signal | Code | Usual meaning |
|---|---|---|
| SIGSEGV 11 | SEGV_MAPERR, fault addr < 0x1000 | null pointer plus a field offset |
| SIGSEGV 11 | SEGV_MAPERR, other addr | dangling or uninitialised pointer |
| SIGSEGV 11 | SEGV_ACCERR | write to read-only memory, or execute non-executable memory; near the stack = overflow |
| SIGSEGV 11 | SEGV_MTEAERR / SEGV_MTESERR | memory tagging caught use-after-free or overflow |
| SIGSEGV 11 | fault addr == pc | jump through a bad function pointer or vtable |
| SIGABRT 6 | SI_TKILL / SI_QUEUE | abort() was called: read the Abort message |
| SIGBUS 7 | BUS_ADRALN | misaligned access (packed structs, casting byte buffers) |
| SIGBUS 7 | BUS_ADRERR | access to a truncated mmap'ed file |
| SIGTRAP 5 | TRAP_BRKPT | __builtin_trap, Rust/Kotlin Native panic, UBSan trap |
| SIGILL 4 | ILL_ILLOPC | unsupported CPU instruction, or jumping into data |
| SIGFPE 8 | FPE_INTDIV | integer division by zero |
| SIGSYS 31 | SYS_SECCOMP | system call blocked by Android's seccomp filter |

## Abort messages

| Message starts with | Meaning |
|---|---|
| `JNI DETECTED ERROR IN APPLICATION` | CheckJNI found misuse: deleted or stale reference, pending exception, wrong type, invalid UTF-8 |
| `Scudo ERROR: invalid chunk state` | double free or free of a pointer malloc did not return |
| `Scudo ERROR: corrupted chunk header` | heap overflow wrote over an allocation header |
| `Scudo ERROR: allocation type mismatch` | new/delete[] or malloc/delete mixed |
| `FORTIFY: ... buffer overflow` | memcpy/strcpy/sprintf past the end of a buffer |
| `FORTIFY: pthread_mutex_lock called on a destroyed mutex` | object with a mutex used after delete |
| `FORTIFY: FD_SET: file descriptor N >= FD_SETSIZE` | more than 1024 fds open; use poll() |
| `fdsan: attempted to close file descriptor` | fd closed twice or by the wrong owner |
| `stack corruption detected` | a local array overflow overwrote the stack guard |
| `terminating with uncaught exception of type` | C++ exception escaped a JNI function or thread |
| `Check failed:` / `assertion` | the library's own check failed |

## Symbolizing

Unstripped libraries are in the build tree:
`app/build/intermediates/merged_native_libs/<variant>/out/lib/<abi>/` (AGP 7+), or
`.../cxx/<variant>/<hash>/obj/<abi>/` for CMake.

```bash
$ANDROID_NDK/ndk-stack -sym app/build/intermediates/merged_native_libs/release/out/lib/arm64-v8a -dump tombstone_00
$ANDROID_NDK/toolchains/llvm/prebuilt/*/bin/llvm-addr2line -C -f -e libfoo.so 0x23e54 0x24f10
llvm-readelf -n libfoo.so | grep 'Build ID'      # must match the tombstone's BuildId
```

- Play Console symbolizes when the release has native debug symbols
  (`android { buildTypes { release { ndk { debugSymbolLevel 'FULL' } } } }`).
- Flutter: build with `--split-debug-info=<dir>` and keep the directory per release, then
  `flutter symbolize -i crash.txt -d <dir>/app.android-arm64.symbols`. Engine (libflutter.so) symbols
  are in the engine's `symbols.zip` for that Flutter version.
- Unity: `libil2cpp.sym.so` or `libil2cpp.dbg.so` from the build's `symbols.zip`.

## Finding heap bugs

| Tool | Where | How |
|---|---|---|
| GWP-ASan | release builds, samples some allocations | `<application android:gwpAsanMode="always">` (Android 11+) |
| HWASan | arm64 debug builds | `-fsanitize=hwaddress`, HWASan system image or Android 14+ with `wrap.sh` |
| ASan | debug builds, any ABI | `-fsanitize=address` with the NDK's `wrap.sh` |
| MTE | Armv9 devices (Pixel 8+) | `android:memtagMode="sync"` in the manifest |
| CheckJNI | debug builds | on for debuggable apps; `adb shell setprop debug.checkjni 1` |

## Common app-side causes

- Finalizer or Cleaner frees native memory that `close()` already freed: make release idempotent.
- A `jobject` kept across JNI calls without `NewGlobalRef`, or used after `DeleteGlobalRef`.
- A Java exception left pending, then more JNI calls before returning.
- A native thread that never called `AttachCurrentThread`, or a `JNIEnv*` shared between threads.
- A Bitmap pixel pointer used after `recycle()` or `AndroidBitmap_unlockPixels`.
- Deep recursion, or a large local array, on a thread created with a small stack
  (`pthread_attr_setstacksize`, or the stackSize argument of `new Thread(...)`).
