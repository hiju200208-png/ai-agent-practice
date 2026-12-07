# Third-party notices — Instructor Starter Kit (local PDF ingestion)

This kit does not redistribute third-party binaries. The packages below are installed from PyPI
by `requirements-ingest.txt` / `requirements-dev.txt`, and each wheel ships its full license texts in
`site-packages/<package>-<version>.dist-info/licenses/`. Keep those texts with any copy of an
installed environment you distribute (for example a pre-built virtual environment or a container image).

## pypdfium2 5.15.2 (default fallback PDF parser, local ingestion only)

- pypdfium2: Apache-2.0 or BSD-3-Clause (documentation and examples: CC-BY-4.0).
  https://github.com/pypdfium2-team/pypdfium2
- Bundled PDFium (build 8149): BSD-3-Clause, Copyright 2014 The PDFium Authors.
  https://pdfium.googlesource.com/pdfium/
- PDFium bundles third-party libraries under permissive licenses, including Abseil and Highway
  (Apache-2.0), ICU (Unicode License), libjpeg-turbo (IJG/BSD), OpenJPEG (BSD-2-Clause),
  libpng (libpng License), libtiff, Little CMS (MIT), zlib (zlib License), HarfBuzz, AGG 2.3,
  fast_float, simdutf and dragonbox. The authoritative list is the wheel's `BUILD_LICENSES/` directory.
- Portions of this software are copyright © The FreeType Project (www.freetype.org). All rights reserved.

## Adobe CMap Resources (Adobe-Korea1-2 mapping)

The synthetic PDF fixture includes CID-to-Unicode mappings for a small set of characters. Source: https://github.com/adobe-type-tools/cmap-resources

Copyright 1990-2023 Adobe. All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are
met:

Redistributions of source code must retain the above copyright notice,
this list of conditions and the following disclaimer.

Redistributions in binary form must reproduce the above copyright
notice, this list of conditions and the following disclaimer in the
documentation and/or other materials provided with the distribution.

Neither the name of Adobe nor the names of its contributors may be
used to endorse or promote products derived from this software without
specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
