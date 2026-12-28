# Bot manifest compatibility

`manifest::parse` accepts the contents of a synthetic bot.yaml or legacy employee.yaml. The reader recognizes block collections, compact list items, inline maps and lists, quoted and plain scalars, simple block text, named anchors and mapping merges. It resolves YAML 1.1 boolean spellings and nulls, binary, octal, hexadecimal, decimal and sexagesimal integers, and finite decimal floats with an optional signed exponent. A present `tools` key wins over `access`, even when null.

| Reference in runner-rs/src/manifest.rs | Local tests | Status |
| --- | --- | --- |
| yaml_reads_into_json_with_the_old_names_as_fallbacks | manifest_legacy_tools_and_watchers, manifest_yaml_scalars | [Hosted rustc diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52286609970) passed, checked build pending |
| plain_scalars_resolve_as_pyyaml_reads_yaml_1_1 | manifest_yaml_scalars, manifest_merge_and_multiline | [Hosted rustc diagnostic](https://github.com/ticoteam/runner-rattle/actions/runs/52286609970) passed, checked build pending |
| Nested flow collections and escapes | manifest_multiline_flow checks comments, multiline arrays and maps, YAML hexadecimal escapes, a mismatched closer and malformed escape | [Hosted rustc diagnostic passed](https://github.com/ticoteam/runner-rattle/actions/runs/52294077479), checked build pending |

Limits are 1 MiB of source, nesting depth 64, 4,096 anchors and 4 MiB of serialized anchor and alias copies. The parser stops at the end of the first document. This is a bounded manifest reader. It lacks a complete YAML grammar, including complex keys, some block scalar indentation and folding rules, and quoted values spanning lines. Scalar Python display for nested collections uses compact JSON. No local environment or credential is read.
