# Avoid source filename copy in Japanese marketing text

## Purpose

When an operator imports a text file, its original filename can be a prior work title, such as `没落令息はクラスメイトの執着に救われる_译文`. Generated Japanese video titles and cover typography must not reuse that filename or a conspicuous continuous fragment of it. The generated copy should instead describe supported plot events, relationships, conflict, or reversal.

## Scope

- Add a profile-saved boolean setting named `marketing_avoid_source_filename_copy`, defaulting to enabled.
- Show it in the GUI next to the title/marketing controls, with a Chinese label stating that Japanese titles and cover copy avoid the imported text filename.
- Use the original imported text filename, without its extension and without job-directory collision suffixes, as the forbidden source string. It is distinct from the novel title and is retained as task input metadata.
- Apply the rule to AI-generated title candidates and all generated cover-prompt text that instructs the image model to render Japanese typography.
- Do not alter the input filename, the job directory name, the video output name, operator-entered fixed series labels, or manually supplied cover copy.
- When the switch is disabled, preserve the present generation behavior.

## Matching policy

Normalize comparison text by removing whitespace, separators, filename extensions, and common translated-file suffixes such as `_译文`; use Unicode-normalized text for comparison. A candidate is rejected if it contains:

1. the normalized source filename; or
2. an exact, consecutive normalized substring of the filename long enough to be visually recognisable (the implementation will use a conservative Japanese-character threshold rather than reject ordinary short words).

The filename itself is never silently treated as a prohibited story fact: only its wording is banned. Character names and genuine story terms remain usable when they are short or not copied as a conspicuous consecutive filename fragment.

## Generation flow

For the marketing-title request, add a runtime instruction containing the forbidden source name and the requirement to create distinct wording. Include the normalized rule/source fingerprint in the marketing cache key so a prior cache created under a different switch or source name cannot be reused.

After parsing candidate titles, validate each candidate against the matching policy. A failure joins the existing validation/retry flow and asks the text model to generate replacement candidates. A local fallback must also avoid deriving a prohibited title from the filename.

For the cover planner, supply the same forbidden-source instruction to the initial planner and policy-rewrite planner. Validate the completed cover prompt's intended exact Japanese text blocks against the rule. If it fails, request a replacement before the image request. Template fallback text must not explicitly command rendering a prohibited candidate title when the option is on.

## Error handling and observability

- Retry messages identify the failure as source-filename copy without exposing unrelated private data.
- If the configured title retry limit is exhausted, use the existing safe local fallback after filtering it. If no valid fallback can be produced, fail the marketing stage with an actionable error rather than emitting a forbidden title.
- Cover prompt validation uses the existing cover prompt retry/error handling; no cover image is requested from a prompt known to contain prohibited source-name copy.
- Saved marketing and cover artifacts retain the generated output and cache fingerprint, but do not add the raw source filename to user-facing generated copy.

## Testing

Focused regression tests will cover: enabled rejection of an exact source filename; enabled rejection of a long Japanese substring such as `没落令息はクラスメイトの執着に救われる`; acceptance of unrelated plot copy and short shared words; disabled compatibility; configuration migration/default; cache invalidation; and cover-planner request/validation behavior.

## Non-goals

This feature does not perform semantic similarity detection or ban independently phrased descriptions of the same plot. It specifically prevents recognizable textual reuse of the imported filename.
