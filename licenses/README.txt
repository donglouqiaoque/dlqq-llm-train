License files bundled with dlqq-llm-train
==========================================

This directory holds license texts for third-party components whose own jar
or package does not embed a complete license text, plus the license of the
non-distributed QQ official Node.js SDK that was used as a protocol reference.
For the authoritative component-to-license mapping see
../THIRD-PARTY-NOTICES.txt.

Files
-----

APACHE-2.0.txt           Apache License 2.0 (full text, with appendix)
APACHE-NOTICE.txt        NOTICE/attribution files of Apache components
MIT.txt                  MIT License, with per-component copyright notices
BSD-3-CLAUSE.txt         BSD 3-Clause License
BSD-2-CLAUSE.txt         BSD 2-Clause License
0BSD.txt                 BSD Zero Clause License
CPL-1.0.txt              Common Public License 1.0
LGPL-2.1.txt             GNU Lesser General Public License 2.1
SAX-PUBLIC-DOMAIN.txt    SAX 1.0 / 2.0 public-domain notice
W3C-2002.txt             W3C Software Notice and License (2002-12-31)
UNICODE-LICENSE.txt      Unicode License V3 (Unicode 16.0 data in CPython)
PYTHON-BUNDLED-LIBS.txt  Third-party native libraries inside the CPython
                         runtime (OpenSSL, libffi, SQLite, zlib, expat,
                         mpdecimal, bzip2, liblzma, zstd, Unicode, CRT)
QQBOT-NODEJS-MIT.txt     MIT license of Tencent's @tencent-connect/qqbot-nodejs
                         1.1.0, referenced only for the QQ Open Platform
                         protocol client; the SDK itself is not distributed

Java dependency mapping (all versions match .runtime\libs)
----------------------------------------------------------

Apache-2.0
  Batik 1.20, POI 6.0.0 (poi, poi-ooxml, poi-ooxml-lite, poi-scratchpad),
  PDFBox 3.0.8, FontBox 3.0.8, XMLBeans 5.4.1, Log4j API 2.26.1,
  XmlGraphics Commons 2.12, Commons Codec 1.23.0, Collections4 4.6.0,
  Compress 1.28.0, IO 2.22.0, Lang3 3.18.0, Logging 1.4.0, Math3 3.6.1,
  FlatLaf 3.8, Gson 2.15.0, java-diff-utils 4.18, zip4j 2.11.6,
  SparseBitSet 1.3, error_prone_annotations 2.50.0, xml-apis-ext 1.3.04.
  JNA 5.19.1 and JNA Platform 5.19.1 are dual Apache-2.0 /
  LGPL-2.1-or-later; this project uses the Apache-2.0 option.
  jSerialComm 2.11.4 is dual LGPL-3.0 / Apache-2.0; this project uses the
  Apache-2.0 option.
  -> APACHE-2.0.txt + APACHE-NOTICE.txt

Apache-2.0 + SAX public domain + W3C-2002
  xml-apis 1.4.01
  -> APACHE-2.0.txt + SAX-PUBLIC-DOMAIN.txt + W3C-2002.txt

BSD-3-Clause
  TwelveMonkeys Common 3.15.3 (common-image, common-io, common-lang),
  TwelveMonkeys ImageIO 3.15.3 (imageio-bmp, imageio-core),
  curvesapi 1.08, native Zstandard inside zstd-jni 1.5.7-29.
  -> BSD-3-CLAUSE.txt

BSD-2-Clause
  zstd-jni 1.5.7-29 JNI bindings.
  -> BSD-2-CLAUSE.txt

0BSD
  XZ for Java 1.12.
  -> 0BSD.txt

MIT
  SLF4J API 2.0.20, SLF4J Simple 2.0.20, usb4java 1.3.0,
  usb4java-javax 1.3.0, libusb4java 1.3.0 Java wrappers.
  -> MIT.txt (the jars that embed META-INF\LICENSE keep their embedded copy)

CPL-1.0
  javax.usb usb-api 1.0.2.
  -> CPL-1.0.txt

LGPL-2.1
  native libusb inside the libusb4java 1.3.0 jars.
  -> LGPL-2.1.txt

Notes
-----

- Some jars already embed their own LICENSE / NOTICE under META-INF
  (for example POI, Batik, PDFBox, SLF4J, JNA, FlatLaf). Those embedded
  copies remain authoritative for their component; the files here are a
  consolidated reference and cover components whose jars embed nothing.
- The bundled JDK ships its own license material under ..\java\legal\.
- The bundled Python runtime ships its own license material under
  ..\python\licenses\ and ..\python\LICENSE.txt.
- The release does not ship torch, numpy, transformers or their transitive
  dependencies; those are installed by the user from the Environment tab.
