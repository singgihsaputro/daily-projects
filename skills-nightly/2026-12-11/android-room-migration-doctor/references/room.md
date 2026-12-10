# Room migrations: what Room checks and how to change a table

## How Room validates a migration

When the installed database version is lower than `@Database(version = N)`, Room finds a chain of
`Migration` objects from the installed version to N, runs them inside one transaction, then compares every
table with what the entities expect. Any difference throws
`IllegalStateException: Migration didn't properly handle: <table>(<entity class>)` with the expected and
found `TableInfo`, and the whole upgrade is rolled back.

Path choice: from the installed version Room takes the step that goes furthest without passing the target,
then repeats. `Migration(1, 3)` is preferred over `1 -> 2 -> 3` when both exist.

## Reading the TableInfo dump

```
Column{name='discount_percent', type='INTEGER', affinity='3', notNull=true, primaryKeyPosition=0, defaultValue='null'}
```

Room 2.6 and later prints the same fields on separate lines (`notNull = 'true'`, `defaultValue = 'undefined'`).

| Field | Compared? | Notes |
|---|---|---|
| name | yes | the column name in SQL (`@ColumnInfo(name = ...)`), not the Kotlin property |
| type | no | only its affinity counts |
| affinity | yes | 1 undefined (NUMERIC), 2 TEXT, 3 INTEGER, 4 REAL, 5 BLOB. Any type containing `INT` is INTEGER |
| notNull | yes | Kotlin non-null types and Java primitives are NOT NULL |
| primaryKeyPosition | yes | 0 = not in the key; 1, 2, ... = position in a composite key |
| defaultValue | only when the entity declares one | `@ColumnInfo(defaultValue = "0")`. A database default is ignored if the entity has none |

Foreign keys compare table, columns, referenced columns, ON DELETE and ON UPDATE. Indices compare
uniqueness, columns and order; an index whose name starts with `index_` matches any other `index_` name.

## What SQLite can and cannot ALTER

| Change | How |
|---|---|
| Add a nullable column | `ALTER TABLE t ADD COLUMN c TEXT` |
| Add a NOT NULL column | `ALTER TABLE t ADD COLUMN c INTEGER NOT NULL DEFAULT 0` (SQLite requires a default) |
| Add an index | `CREATE INDEX IF NOT EXISTS index_t_c ON t (c)` |
| Rename a table | `ALTER TABLE old RENAME TO new` |
| Rename a column | `ALTER TABLE t RENAME COLUMN a TO b` needs SQLite 3.25 (Android 11, API 30); otherwise recreate |
| Drop a column | `ALTER TABLE t DROP COLUMN c` needs SQLite 3.35 (Android 14, API 34); otherwise recreate |
| Change type, NOT NULL, default, primary key or foreign keys | recreate the table |
| Add a primary key, UNIQUE or REFERENCES column with a default | recreate the table |

Recreate pattern:

```sql
CREATE TABLE IF NOT EXISTS `_new_t` (... createSql from the new N.json ...);
INSERT INTO `_new_t` (a, b, c) SELECT a, b, COALESCE(c, 0) FROM `t`;
DROP TABLE `t`;
ALTER TABLE `_new_t` RENAME TO `t`;
CREATE INDEX IF NOT EXISTS ... ;   -- every index of the new version
```

Copy the createSql from the exported schema, replacing `${TABLE_NAME}`: it is exactly what Room expects,
including `AUTOINCREMENT`. When a table has foreign keys, end with `PRAGMA foreign_key_check(t)` and handle
any rows it returns.

## AutoMigration

`@Database(version = 4, autoMigrations = [AutoMigration(from = 3, to = 4)])` works when both schema files
exist and the change is additive: new tables, nullable columns, NOT NULL columns with
`@ColumnInfo(defaultValue = ...)`, new indices. Renames and deletions need a spec:

```kotlin
@RenameColumn(tableName = "customers", fromColumnName = "phone", toColumnName = "phone_number")
class Rename3To4 : AutoMigrationSpec

AutoMigration(from = 3, to = 4, spec = Rename3To4::class)
```

## Testing a migration

```kotlin
@get:Rule
val helper = MigrationTestHelper(InstrumentationRegistry.getInstrumentation(), KasirDatabase::class.java)

@Test fun migrate3To4() {
    helper.createDatabase("test.db", 3).apply {
        execSQL("INSERT INTO customers (id, name, phone, loyalty_points) VALUES (1, 'Sari', '0812', 0)")
        close()
    }
    helper.runMigrationsAndValidate("test.db", 4, true, MIGRATION_3_4)
}
```

The test needs the schema files as test assets:
`android { sourceSets { getByName("androidTest").assets.srcDir("$projectDir/schemas") } }`.

## Other common errors

| Message | Meaning |
|---|---|
| `A migration from 3 to 4 was required but not found` | no Migration(3, 4) registered with `addMigrations`, or an older build was installed over a newer one (downgrade) |
| `Room cannot verify the data integrity ... Expected identity hash` | entities changed but the version number did not |
| `duplicate column name` | two steps add the same column, or a released migration was edited |
| `Cannot add a NOT NULL column with default value NULL` | `ADD COLUMN ... NOT NULL` without `DEFAULT` |
| `Pre-packaged database has an invalid schema` | the asset database does not match the entities: fix the file, not a Migration |
