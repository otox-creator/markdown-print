# Markdown Print

Turn a UTF-8 Markdown file into an HTML reading copy and a printable PDF. The default output is A4 with a serif body face. You can check the result before saving it, and optionally carry the original source inside the PDF.

## Start here

The checkout uses [uv](https://docs.astral.sh/uv/) to manage Python 3.12 or newer and the versions in [uv.lock](uv.lock). WeasyPrint needs Pango. On macOS, install missing prerequisites with `brew install uv pango`. On other platforms, follow [WeasyPrint's installation guide](https://doc.courtbouillon.org/weasyprint/stable/first_steps.html#installation).

~~~sh
./start.sh
./start.sh examples/field-notes.md --theme technical --toc --check --open
./validate.sh --strict --out-dir output/checks
~~~

The first command renders [the original example](examples/lorem-ipsum.md). The second renders [a field report](examples/field-notes.md) and opens the PDF. The last checks both examples. The first run downloads Python dependencies. Later runs use the locked environment. The launchers handle a broken interpreter link in .venv and keep your working directory intact.

For your own file, use a relative or absolute path. Quote paths containing spaces.

~~~sh
./start.sh "/path/to/my notes.md" --pdf-only --out-dir output
./start.sh notes.md --html-only
./start.sh notes.md --output output/handout.pdf --check --overwrite
./start.sh notes.md --watch --open
~~~

Run the checkout commands directly as shown, or activate the environment with `source .venv/bin/activate` and use **mdprint** and **mdprint-validate**. The original Python entry points remain available.

## Which files will it change?

By default, rendering creates both outputs beside the input. If either requested filename is taken, the pair shares a new suffix such as notes-k3f9.html and notes-k3f9.pdf. The same suffix applies to the optional JSON manifest.

| Option | Behavior |
| --- | --- |
| --versioned | Preserve existing files. This is the default, including with --output. |
| --overwrite | Replace the requested output files. Input files remain protected. |
| --fail-if-exists | Exit before rendering if any target exists. |
| --output PATH or -o PATH | Request a single .pdf or .html by name. |
| --out-dir DIR | Write the requested formats into this directory. |
| --watch | Rebuild on changes to Markdown, CSS or loaded local assets. Reuse the paths chosen on the first successful build. Stop if another program edits those outputs. |
| --check | Run integrity checks before publishing. Failed checks leave previous outputs in place. |
| --open | Open the PDF, or the HTML for HTML-only builds, using the system viewer. |

Each file is staged before publication. Publication is atomic per file. A disk error partway through publication can leave a partial pair. The validator checks the source and HTML digests to identify mixed builds.

## Styling and Markdown

| Theme | Intended use |
| --- | --- |
| classic | Reports and essays with blue headings and a serif body |
| technical | Compact sans serif, teal headings and highlighted code |
| report | Business reports with a prominent title and dark table headers |
| minimal | Restrained neutral headings and light rules |
| print | Compact black and white output for paper |

Use **--paper A4**, **A5**, **Letter** or **Legal**. Set **--title** to override metadata. Otherwise the first parsed H1 supplies the title, with the input stem as the fallback. Set **--lang** to a language tag such as en-GB. The default is en.

**--css** appends the specified file after the theme. A short override is enough. For example, [field-notes.css](examples/field-notes.css) moves a section to a new page. Screen styling limits reading width. Print styling adds running headings, page numbers, repeated table headers and break rules. Short tables stay together where possible. Long tables may split.

The parser supports tables, strikethrough, lists, quotations, code fences and footnotes. Its Markdown dialect uses markdown-it-py's js-default preset with extensions. It does not claim complete GitHub compatibility.

* Write a link like [the measurements](examples/field-notes.md#the-measurements) using a lowercase heading with hyphens between words. Repeated IDs receive -1, -2 and so on. **--toc** links to headings through level four and shows page references in WeasyPrint.
* A standalone Markdown image with a quoted title uses that title as its caption. Its bracketed text supplies the image description.
* Add a language after an opening code fence to enable Pygments highlighting. Unknown languages remain plain code.
* Use a dollar sign on each side of an inline expression with no padding, and double dollar signs on separate lines for a display equation. [Mathtext syntax](https://matplotlib.org/stable/users/explain/text/mathtext.html) covers sums, fractions, roots and Greek letters. Unsupported expressions fail with a diagnostic. Escape ambiguous literal dollars with a backslash. Inline code and code blocks stay literal.
* Equations render as vector images with the expression as alternative text in WeasyPrint. The fallback uses raster equations.

## Portable files and editable PDFs

~~~sh
./start.sh examples/field-notes.md --theme technical --toc \
  --css examples/field-notes.css --self-contained --embed-source \
  --manifest --check --out-dir output/pdf

./start.sh extract output/pdf/field-notes.pdf --out-dir output/recovered
~~~

Use the PDF path printed by the first command if it received a suffix. Extraction requires a **new directory**. Without --out-dir, it creates a sibling directory ending in -source. The extractor verifies the manifest, filenames and SHA-256 checksums before writing any file.

* HTML includes images and custom CSS resources as data URLs. **--self-contained** also embeds DejaVu Sans, Serif and Mono from Matplotlib with their license notices. This adds several megabytes. Characters outside the bundled fonts still need a suitable fallback or a supplied font.
* **--embed-source** adds the original Markdown bytes, supplied CSS, loaded local and remote assets and manifest.json as PDF attachments. It is off by default. Check for comments, private notes and licensed assets before sharing. Checksums detect changes but do not authenticate the sender.
* **--manifest** writes a separate .manifest.json containing output settings, versions, the HTML digest and SHA-256 hashes for the input files.
* Files beneath the source directory retain their relative locations. External files and downloads use _external and _remote directories. Their original references may need updating after extraction. Identical pagination on different computers depends on matching fonts, layout libraries and settings.

## Validation

~~~sh
./validate.sh notes.md --json output/checks.json
./validate.sh notes.md --no-render
./validate.sh notes.md --no-render --stem output/notes-k3f9
./validate.sh notes.md --no-render --reference approved.pdf --tolerance 0.01
~~~

**Default validation makes a fresh, versioned pair** from the default rendering options. The validator checks those exact bytes and prints both paths. For a custom theme or stylesheet, render with --check. To inspect an existing pair use --no-render and point --stem at its path without the extension. A missing file, old modification time, changed Markdown, mismatched HTML digest or changed local asset under the source folder fails validation. Remote and outside-root resources are not fetched again. Pre-0.2 PDFs lack a build identity and must be regenerated once.

The report lists failures and warnings separately.

* **Failures** include missing or reordered source text in HTML, corrupted code, missing PDF text, missing images, broken fragment links, duplicate IDs, likely missing glyphs, blank pages, content beyond page edges and failed reference checks.
* **Warnings** include missing image descriptions, missing PDF tags, unembedded fonts, possible isolated headings, split tables, wrapped code and changed external link annotations.
* **--strict** turns warnings into failures. Exit status 0 means the requested checks passed, 1 means a failure and 2 means invalid command syntax. **--json** writes one record per input, including failures. It replaces the specified JSON report.
* **--reference** compares corresponding PDF pages at the same resolution (default 96 DPI). It divides absolute colour differences by the ink on either page. The default tolerance permits a 1% difference per page. For repeatable tests, keep a reviewed PDF produced with the same fonts, theme and renderer. A PDF from another tool such as Pandoc can also be inspected, though its layout may differ deliberately.
* The old aggregate similarity score has been retired. **--min-score** now applies only to character coverage. Missing content can fail even with 100% coverage. Text extraction, code indentation and page-layout checks are heuristics. Review important documents visually. Tagged output alone does not establish accessibility compliance.

### Optional browser checks

The checkout installs the Python browser adapter. Install the matching engines once if you want screenshots.

~~~sh
PLAYWRIGHT_BROWSERS_PATH="$PWD/.pw-browsers" .venv/bin/python -m playwright install webkit firefox
./validate.sh notes.md --no-render --width 390 --engine webkit gecko
~~~

Use either engine or both. The check runs offline, blocks document scripts, checks image loading and horizontal page overflow, and saves full-page screenshots under .validate-cache. Firefox uses separate app data on macOS. Requested engines that fail to start produce a failure. No browser is required for regular validation.

## Resource policy and limitations

Local images resolve from the Markdown directory. Font and image URLs in custom CSS resolve from the CSS directory. PNG, JPEG, GIF, WebP and simple SVG files are supported. SVG scripts, style blocks and external references are rejected. CSS imports are disabled. Keep individual assets under 16 MiB and source bundles under 128 MiB.

By default raw HTML displays as text, network assets are blocked and local resources must remain under the relevant input directory. **--allow-html** permits a limited set of structural tags. **--allow-remote** enables HTTP and HTTPS asset downloads without redirects. **--allow-outside** permits local assets outside those roots. Only enable these for inputs you trust. Rendering arbitrary untrusted documents or CSS requires additional process isolation.

The default engine is WeasyPrint. **--engine weasyprint** requires it explicitly. Auto mode uses xhtml2pdf if WeasyPrint cannot load and the fallback extra is installed. **--engine xhtml2pdf** selects it directly. The fallback has simplified CSS, no running headers or page counters, and no tagged PDF output. Render-time errors are reported directly.

## Development and installation

~~~sh
uv sync --frozen --all-extras
uv run --frozen --all-extras pytest
uv run --frozen --all-extras ruff check markdown_print tests
uv build --wheel
~~~

For an independent installation use `python -m pip install .` in a Python 3.12+ virtual environment. Install `'.[browser,fallback]'` for both optional extras. Use the installed commands directly. The checkout launchers require uv. The lockfile provides the tested Python dependency versions. Native Pango libraries, fonts and optional browser binaries are managed separately.

The CLI lives in [cli.py](markdown_print/cli.py). [pipeline.py](markdown_print/pipeline.py) coordinates builds, [document.py](markdown_print/document.py) handles Markdown, and [pdf.py](markdown_print/pdf.py) handles PDF output and source recovery. Validation rules live in [checks.py](markdown_print/checks.py).
