# Limitations

Honest notes on what this project does not do (yet).

- **Mock heuristics are keyword-based.** They miss attacks without tell-tale words, e.g. a
  display-name impersonation asking for a "quick confidential payment" (eval case
  `ceo-impersonation-no-keywords`, marked as an expected failure). They can also be gamed by
  an attacker who knows the patterns. Real mode adds the model's judgement on top, but the
  code guards are the same.
- **Real (Claude) mode has not been evaluated in this repository.** It is implemented and its
  request/response handling is tested against real SDK types, but no API calls have been made.
  Run `inbox-assistant eval` without `--mock` to measure it yourself.
- **Leak detection is approximate.** Drafts are checked for 8-word overlaps, identifiers,
  amounts, phone/account numbers, addresses and correspondent names from other
  conversations. A model paraphrasing another email's content without any of those would not
  be caught.
- **Due dates** are normalised to ISO only when stated or unambiguous; relative phrases are
  resolved against the email's date, not today's date. Time zones are ignored.
- **HTML visibility** detection covers inline styles and `hidden`/`aria-hidden` attributes,
  not CSS classes from `<style>` blocks, off-screen positioning or images of text.
- **Threading** falls back to subject + shared participant when headers are missing; two
  unrelated conversations with the same subject and sender would be merged.
- **Attachments** are listed by name only. Malicious attachments are not scanned, and their
  names are untrusted text.
- **Scale**: each conversation is one API call, run sequentially. Large mailboxes would want
  batching (the Message Batches API) and caching of unchanged threads.
- **No calendar or contacts integration.** Meeting requests become tasks and drafts, not
  calendar events.
