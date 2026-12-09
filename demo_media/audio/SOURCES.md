# Demo audio sources

Public-domain LibriVox readings from archive.org, re-encoded to 32 kbps mono MP3 with
`ffmpeg -i <source> -map_metadata -1 -map 0:a -ac 1 -ar 22050 -c:a libmp3lame -b:a 32k <file>`.

| File | Poem | archive.org source |
| --- | --- | --- |
| `the_eagle.mp3` | "The Eagle", Alfred, Lord Tennyson | `the_eagle_2209.poem_librivox/eagle_tennyson_ik_64kb.mp3` |
| `ozymandias.mp3` | "Ozymandias", Percy Bysshe Shelley | `ozymandias_librivox/ozymandias_of_egypt_shelley_krs_64kb.mp3` |
| `invictus.mp3` | "Invictus", William Ernest Henley | `invictus_2305.poem_librivox/invictus_henley_ikl_64kb.mp3` |
| `because_i_could_not_stop_for_death.mp3` | "Because I Could Not Stop for Death", Emily Dickinson | `couldnotstop_1305_librivox/couldnotstop_dickinson_jcm_64kb.mp3` |
| `jabberwocky.mp3` | "Jabberwocky", Lewis Carroll | `jabberwocky_librivox/jabberwocky_carroll_zf_64kb.mp3` |
| `stopping_by_woods.mp3` | "Stopping by Woods on a Snowy Evening", Robert Frost | `stopping_by_woods_1901.poem_librivox/snowyevening_frost_jk_64kb.mp3` |

Download URLs are `https://archive.org/download/<source>`.
