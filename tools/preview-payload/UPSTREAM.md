# Upstream provenance

The files `internal/linkpreview/linkpreview.go` and `internal/linkpreview/linkpreview_test.go` are unmodified copies from openclaw/wacli tag v0.20.0. Their upstream MIT license is retained as `UPSTREAM-LICENSE`.

- Source: https://github.com/openclaw/wacli/tree/v0.20.0/internal/linkpreview
- linkpreview.go Git blob SHA: 6e0a95ff0c2cdd78f2fef395f0c472b84bac661a
- linkpreview_test.go Git blob SHA: 968e292ff2e866c39d5ddb3a1bb1d2984f23f04b

This module is separate from the installed wacli and running receiver. It is not an official wacli release; original additions use the project’s [MIT License](../../LICENSE). The payload-builder command never connects to WhatsApp, reads account stores or sends messages. The separate opt-in `requiredsend` library accepts an existing connected client for explicitly authorized group sends; see its calling and safety contract in `requiredsend/README.md`. It does not create an account connection or deploy a sender.
