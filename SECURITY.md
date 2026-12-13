# Security and privacy

Markdown Print is a local tool for trusted files. Rendering invokes native font,
image and PDF libraries. Treat Markdown, stylesheets, fonts, PDFs for comparison
and recovered attachments as inputs from their respective authors.

## Before automating

- Keep the default resource restrictions. A document can include files from
  its input folder. Give each job a directory containing only its intended assets.
- If you accept uploads, isolate the process from credentials, private files and
  the network. Limit memory, CPU time and disk usage outside the renderer.
  The built-in file checks alone cannot provide this isolation.
- Use `--allow-remote` only with trusted URLs. The renderer can reach services
  available to the machine running it. Leave `--allow-outside` off unless you
  have reviewed the local paths.
- Use a new directory for extracted files. Inspect them before opening or
  rebuilding. A checksum verifies consistency with the included manifest.
  Anyone who can replace both can generate a matching checksum.

## Before sharing

The HTML contains copies of loaded assets. A PDF made with `--embed-source`
also includes the original Markdown, CSS, comments and assets. Rebuild without
that flag to share a PDF without source attachments. Check validation reports
and logs for local paths, private URLs and excerpts before posting them.

## Reporting a problem

For a sensitive issue, use the repository's private vulnerability reporting
option if available. Otherwise request a private contact without posting the
sensitive details. Include the version, platform and a minimal example made
with synthetic data. Keep private documents and credentials out of reports.
