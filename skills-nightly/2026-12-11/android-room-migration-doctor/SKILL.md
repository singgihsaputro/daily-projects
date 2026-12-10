---
name: android-room-migration-doctor
description: Explains Android Room database migration crashes and writes the migration SQL. Reads the "Migration didn't properly handle" Expected/Found TableInfo dump (old one-line and Room 2.6+ multi-line formats, from logcat or a crash report) and lists the real differences the way Room compares them - missing or extra columns, NOT NULL vs nullable fields, type affinity, primary key, declared defaults, foreign keys and indices - then gives the ALTER TABLE or recreate-table SQL, using the exact createSql from the exported schema when available. Diffs two exported schema JSON files into a ready Migration object, spots renamed columns and tables, and says when AutoMigration can do it instead. Scans the app sources for Migration objects that were never passed to addMigrations and versions with no path to the current one. Also explains "A migration from X to Y was required but not found", identity hash errors and SQLite errors during a migration. Use when an Android app crashes after a Room database version upgrade.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Android Room Migration Doctor

`scripts/room_doctor.py` explains Room migration failures and writes the SQL that fixes them. It needs Python
3.8+ and nothing else, and makes no network calls.

## What to ask the user for

1. **The crash** (if there is one): the stack trace from Logcat, Play Console or the crash reporter, starting
   at `java.lang.IllegalStateException`. With `adb logcat -d > crash.txt` the logcat prefixes are fine.
2. **The exported schemas** (recommended): the folder set by `room.schemaLocation`, usually
   `app/schemas/<package>.<DatabaseClass>/` with `1.json`, `2.json`, ... If `exportSchema` is off, ask them to
   turn it on and build once; old versions can be rebuilt from the git tags of past releases.
3. **The module sources** (optional): `app/src/main` so the script can see `@Database(version = ...)`, every
   `Migration(a, b)` and the `.addMigrations(...)` call.

## Steps

1. Run what fits:

   ```bash
   # explain a crash; with schemas the CREATE TABLE is copied exactly from the matching N.json
   python3 scripts/room_doctor.py crash.txt --schemas app/schemas/com.example.AppDatabase
   # write the migration between two released versions
   python3 scripts/room_doctor.py --schemas app/schemas/com.example.AppDatabase --from 3 --to 4
   # check that every installed version can reach the current one
   python3 scripts/room_doctor.py --schemas app/schemas/com.example.AppDatabase --source app/src/main
   ```

   Two schema files can also be passed directly: `room_doctor.py 3.json 4.json`. `--json` gives
   machine-readable output. Exit code: 0 = nothing wrong or no changes, 1 = problems found or SQL needed,
   2 = input not recognised.
2. Read the **Verdict** and each finding. For a schema mismatch, the bullet list is what Room actually
   compares: column names, type affinity (not the type text: `INT` and `INTEGER` are the same), NOT NULL,
   primary key position, defaults the entity declares, foreign keys and indices. A Kotlin field without `?`
   is NOT NULL.
3. Put the SQL into the `migrate()` of the right `Migration(from, to)` and register it with
   `.addMigrations(...)`. Placeholders for new NOT NULL columns (`0`, `''`) and for NULLs copied into a
   column that becomes NOT NULL are listed under Notes: ask the user which value existing rows should get.
4. If a rename was detected, confirm it with the user: a removed column and an added one with the same type
   can also be two unrelated changes, and then the old data should not be copied.
5. Verify: add a `MigrationTestHelper` test that creates the old version, runs the migration and calls
   `runMigrationsAndValidate(..., true, MIGRATION_3_4)`, or install the previous release on a device, add
   data, then install the new build. Run the script again with `--source` to confirm every old version has a
   path.

## What to tell the user

- Which table and column caused the crash, in one sentence, and why (for example "the migration added
  `discount_percent` without NOT NULL, but the Kotlin field is `Int`").
- The Migration code to paste, and which values to confirm.
- That a failed migration is rolled back, so devices that crashed are still on the old version and the next
  build with the fixed migration repairs them. A destructive fallback (`fallbackToDestructiveMigration`)
  hides the crash by deleting the user's data.

## Limits

- The crash shows one table at a time: after fixing it, the next mismatching table can appear. Diffing the
  two schema versions shows all of them at once.
- Rename detection is a guess (one removed and one added column of the same type). Always confirm it.
- Without the exported schema, the CREATE TABLE is rebuilt from the error message, which cannot show
  `AUTOINCREMENT` and lists columns in the order the message gives.
- The source scan reads `Migration(a, b)`, `AutoMigration(from, to)` and `.addMigrations(...)` with regular
  expressions. Migrations built in loops or in another module are not seen.
- The SQL is written for SQLite as shipped on Android. Check it against the app's `minSdk` before using
  `RENAME COLUMN` or `DROP COLUMN`.

More detail on the TableInfo fields, SQLite limits and testing is in `references/room.md`.
