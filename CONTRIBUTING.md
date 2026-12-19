# Contributing to Kpelle Phrase Collector

Kpelle Voice is a personal project by Samuel Bondo, building an
English–Kpelle translator from phrases taught and checked by native
speakers, with real recorded voices. Contributions are welcome.

## The two rules that protect the project

1. **Native-speaker checking.** A phrase is only published (`checked`)
   after a native Kpelle speaker has checked it. Never add a guessed or
   machine-generated translation as if it were checked. New phrases start
   as `pending` until Samuel or a trusted checker approves them.
2. **Voice consent.** Only upload a recording with the speaker's clear
   permission. Every recording needs the speaker's name and the consent
   box ticked. No consent, no recording.

## Contribute phrases or voices (no code needed)

1. Create an account at `/register` on the deployed site (or run the app
   locally, see README).
2. Add a phrase with its English, Kpelle, and phonetic spelling if you
   know it. It starts as `pending`.
3. If you are a native speaker, add your voice recording to a phrase:
   upload an audio file or record in the browser, with your name and
   consent.
4. Samuel or a checker reviews and approves. Approved phrases appear in
   the translator immediately.

## Contribute code

1. Fork the repository and create a branch.
2. Run locally: see "Run locally" in [README.md](README.md).
3. Run the tests before opening a pull request:

   ```bash
   python -m pytest tests/ -v
   ```

4. Keep changes small and focused. Do not commit secrets, `.env` files,
   databases, or audio recordings of people without their consent.
5. Open a pull request describing what changed and how you tested it.
   GitHub Actions runs the test suite automatically on every PR.

## Questions

Open an issue on GitHub. For phrase corrections, include the English,
your suggested Kpelle, and how you know it (native speaker, family,
teacher) so it can be checked properly.
