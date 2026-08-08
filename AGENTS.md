# defdiff

`defdiff` compares Python call trees between Git revisions. Calls are resolved
statically from the AST, and changes below each public entry point are reported.

## Style

- Order modules top-down. Define major types and functions first and then their (private) subroutines.
- Design slightly larger modules, divided along well-considered conceptual boundaries.
- Use modern Python typing (e.g., `type T = ...`, `Foo[T]`, etc)
- Avoid complicated multi-line expressions when possible, especially those imposed by the formatter.

## Documentation

- Write comments, docstrings, and other prose (e.g. PR descriptions) in ASD-STE100 Simplified Technical English.
- Do not use decorative comments.
