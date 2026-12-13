# Local safety and reporting

Process copies of maps you are entitled to use, on a local filesystem you
control. Keep backups elsewhere. The CLI is not an upload service, sandbox,
content sanitizer, archive extractor or substitute for a trusted image decoder.

## Guardrails

- Still PNG/JPEG/WebP only. Keep Pillow and its codec libraries updated.
  No image should exceed 12,000 px on either axis or 24 million pixels total.
- At most 1,024 directory entries, 32 input files, 32 MiB per input, 64 MiB
  of combined input and 48 million decoded pixels in one batch.
- UTF-8 JSON; duplicate keys and non-finite numbers are refused. Maximum
  structure depth 48 and 300,000 structural delimiters outside strings.
- No more than 500 print tiles per PDF or 1,000 per batch, excluding optional
  guide pages. Artifact budget 512 MiB before the optional archive. Each
  manifest is limited to 8 MiB. Leave space for staging and a second copy
  in the archive. These are input and output bounds, **not** hard RAM,
  CPU, execution-time or filesystem quotas.
- Avoid shared, removable or concurrently modified directories. The tool
  refuses symbolic-link path components and existing destinations, checks
  normalized output names case-insensitively, stages files separately and
  publishes each with a no-replace operation. It does not defend a directory
  against an active local writer or guarantee crash recovery.
- An output stem and each variant label are limited to 90 ASCII characters
  after normalization. Rename ambiguous files. Treat any diagnostics,
  filenames, manifests and UVTT extension fields as potentially sensitive.
  Do not share originals or error logs without reviewing them.
- SHA-256 is for accidental damage and reproducibility. Someone able to
  replace the complete pack can replace its digests. Keep expected hashes
  separately and do not take a passing result as permission to open a file.

## Reporting

If a private security reporting channel is available for this project,
use it for the affected version, operating system, impact and a minimal,
non-sensitive description. If not, ask the maintainer for a private route
without posting details publicly. Do not include private maps, credentials,
customer names or executable attachments. No security-response time or
supported-version guarantee is promised.
