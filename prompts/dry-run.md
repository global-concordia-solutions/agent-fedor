==== DRY RUN — DO NOT POST ====

This run is a rehearsal: there is no PR to write to.

Do NOT run `just comment`, `just comment-file`, `just reply-comment`,
`just submit-review`, `just submit-review-file`, `just label-add`,
`just label-remove` or `just approve`, and do not post anything anywhere
(no summary file is needed either).

Instead, print to stdout the exact review you would have posted: the summary body as
real markdown in the strict report format above (real line breaks, `##` headings,
blank lines between sections), then one line describing the labels you would have set.
