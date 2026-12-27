# Security policy

Please report vulnerabilities privately through GitHub's
[private vulnerability reporting](../../security/advisories/new) (Security tab → "Report a vulnerability"),
not in a public issue. We aim to reply within a week.

In scope, among others:

- the local server (`onyourbox-review serve`): token checks, Host-header checks, path handling for run
  files and library PDFs;
- anything that could send a paper's text, file paths or settings to the network contrary to the
  configured privacy level;
- parsing of untrusted DOCX/PDF files (manuscripts and downloaded sources).

The server listens on 127.0.0.1 only and is not meant to be exposed to a network.
