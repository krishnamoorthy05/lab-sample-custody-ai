# Keeping the log in FileMaker

The log needs one table with four fields, and two settings that protect it. You make them in FileMaker Pro, because the Data API can't.

This was written from the Claris guides and tested against a [stand-in](../tests/fake_filemaker.py), not against a real FileMaker Server. Try it on a copy first.

## 1. The table

Make a table called `Entries`:

| Field | Type | Options |
|---|---|---|
| `number` | Number | Validation: **Unique value**. Validate data in this field: **Always**. Turn off "Allow user to override during data entry" |
| `previous` | Text | |
| `hash` | Text | |
| `event` | Text | |

**Don't leave out the unique number.** FileMaker can't lock the table while an entry is checked and added, so it is this rule that turns one of two people away when both record at once. The tool can't see whether the rule is on. Without it, two entries can get the same number. `custody verify` would then report the log as broken, and nobody could add to it.

## 2. The layout

Make a layout that is also called `Entries` and shows those four fields. Leave portals and other large fields off it, because everything on the layout is sent each time.

## 3. The account

Make an account for the tool, with its own privilege set:

- **Records in `Entries`:** view and create only. No edit and no delete.
- **Extended privilege:** `fmrest`, which allows the Data API.

The log would show a changed entry anyway. This stops most changes from happening at all.

## 4. The settings

```bash
export CUSTODY_FILEMAKER_SERVER=https://fms.example.com
export CUSTODY_FILEMAKER_DATABASE="Lab Custody"
export CUSTODY_FILEMAKER_ACCOUNT=custody
read -rs CUSTODY_FILEMAKER_PASSWORD && export CUSTODY_FILEMAKER_PASSWORD

custody --filemaker status
```

Every other command works the same way with `--filemaker` in front, except `init`.

## Showing entries to people

The `event` field holds one entry as JSON. To show who did what on a layout, add calculation fields that read it:

```
JSONGetElement ( event ; "sample_id" )
JSONGetElement ( event ; "action" )
JSONGetElement ( event ; "by" )
JSONGetElement ( event ; "at" )
```

A calculation always follows the entry. A copy in a normal field could be edited, and then it would say something else than the log.

## When the connection drops

The tool then can't know whether its entry was saved. It reads the log again, and sends the same entry once more if it isn't there. If the first one arrives late after all, the unique number keeps the second out, so the entry is never in the log twice. If the server stays away, the message says that the entry may be there. Look at the sample's history before you record it again.

## What to expect

Each command reads the whole log, a thousand entries to a page, because a chain can only be checked from its start. That suits a log of some thousands of entries. I haven't measured it on a real server.

## Sources

- [Claris FileMaker Data API Guide](https://help.claris.com/en/data-api-guide/)
- [Defining field validation](https://help.claris.com/en/pro-help/content/field-validation.html)
- [FileMaker error codes](https://help.claris.com/en/pro-help/content/error-codes.html)
