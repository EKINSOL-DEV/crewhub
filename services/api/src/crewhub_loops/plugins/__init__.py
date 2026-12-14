"""CL-259 plugins: a plugin is ONE folder `plugins/<id>/` of TRUSTED code (read like a pull
request, installed by a
deploy). `loader.py` finds and starts them, `migrations.py` runs their own tables, `context.py` is
what a plugin
gets. See `plugins/hello/` for the smallest one."""
