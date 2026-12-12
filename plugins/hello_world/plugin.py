import termora_plugin as tp


def activate(ctx: tp.PluginContext):
    """Render a minimal Hello World panel in Termora."""
    panel = ctx.panel("main")
    panel.render(
        tp.ui.column(
            tp.ui.heading("Hello World"),
            tp.ui.text("Plugin started successfully."),
            tp.ui.divider(),
            tp.ui.outputs(
                "hello_output",
                [
                    {
                        "id": "hello",
                        "title": "Output",
                        "text": "Hello World!\\nPlugin started successfully.\\nReady.",
                        "status": "ok",
                    }
                ],
            ),
        )
    )
    ctx.log.info("Hello World plugin activated.")
