# The coverage probe's sentences

One sentence per line, per caption language (`<code>.txt`): the first 100
sentences of the FLEURS test split's transcripts in that language, with
whitespace collapsed.

`tools.dictionaries.coverage` splits them with the pack's word split and
counts how many content words the pack has an entry for. A language is
offered as a basic dictionary only if that share reaches the basic tier's
floor of 90 %.

- FLEURS: Google, https://huggingface.co/datasets/google/fleurs, CC BY 4.0.
- FLEURS's sentences are FLoRes-101's (Meta AI). Its repository gives
  FLORES-200, the later set, as CC BY-SA 4.0 and states no licence for
  FLoRes-101 itself (read 2026-11-08):
  https://github.com/facebookresearch/flores
- Read text, not conversation: real captions have more names and slang,
  so they will miss more.

`en.txt` is English's, the same way: what
`tools.dictionaries.english_check` measures `ecdict-en.sqlite`'s English
meanings on. English isn't a pack.
