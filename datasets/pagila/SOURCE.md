# Pagila (second dataset)

Pagila is a sample PostgreSQL database for a fictional DVD-rental shop: films, actors, customers, stores, staff, rentals and payments. It is the PostgreSQL port of MySQL's "Sakila" sample. People use it to teach and test SQL.

We use it as the **second dataset** that `attach-dataset pagila` loads (brief item B3). It has different tables and different field names from the music dataset. That makes it a fair test that discovery works without code edits (B4, B5).

| | |
|---|---|
| Upstream | https://github.com/devrimgunduz/pagila |
| Version | v3.1.0, commit `fef9675` |
| Licence | MIT-style permission notice in `LICENSE.txt`, which is vendored unchanged. The upstream README calls it the PostgreSQL licence. Both allow redistribution. |
| Files | `pagila-schema.sql`, `pagila-data.sql`, `LICENSE.txt`, unchanged from upstream |

Checksums (sha256):

```
8ce358e4c8014087b85296694a0893887bd7a4190e3ce407f2721b86b98e5707  pagila-schema.sql
fb81bec377687c83e11d2a24916ae28656d85550bf0ada798305bf7e2af9823b  pagila-data.sql
516e7dac679ac1eeb62d5614b01c4e7318154e9a147377d6264954215997ff38  LICENSE.txt
```

The schema writes `public.` and `OWNER TO postgres` explicitly. So it is loaded into its own database (`ds_pagila`) as the superuser, and `reader` is then granted SELECT.
