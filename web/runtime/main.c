/* A CPython interpreter holding only what the renderer needs, with Pillow's C
 * code linked in. JavaScript starts it once, then calls render_request(). */
#include <Python.h>
#include <emscripten.h>

PyMODINIT_FUNC PyInit__imaging(void);
PyMODINIT_FUNC PyInit__imagingft(void);
PyMODINIT_FUNC PyInit__imagingmath(void);
PyMODINIT_FUNC PyInit__webp(void);

static PyObject *render;
static PyObject *result;

static int check(PyStatus status) {
    if (PyStatus_Exception(status)) {
        fprintf(stderr, "%s\n", status.err_msg ? status.err_msg : "Python failed to start");
        return 0;
    }
    return 1;
}

/* Print the current exception as "KeyError: 'name'", after the functions it
 * passed through. */
static void print_error(void) {
    PyObject *error = PyErr_GetRaisedException();
    if (!error) {
        return;
    }
    PyObject *trace = PyException_GetTraceback(error);
    for (PyTracebackObject *item = (PyTracebackObject *)trace; item; item = item->tb_next) {
        PyCodeObject *code = PyFrame_GetCode(item->tb_frame);
        const char *file = PyUnicode_AsUTF8(code->co_filename);
        const char *name = PyUnicode_AsUTF8(code->co_qualname);
        fprintf(stderr, "  %s: %s\n", file ? file : "?", name ? name : "?");
        Py_DECREF(code);
    }
    Py_XDECREF(trace);
    PyObject *message = PyObject_Str(error);
    const char *text = message ? PyUnicode_AsUTF8(message) : NULL;
    fprintf(stderr, "%s: %s\n", Py_TYPE(error)->tp_name, text ? text : "?");
    Py_XDECREF(message);
    Py_DECREF(error);
    PyErr_Clear();
}

/* Register the Python modules in ``bundle``, which must stay in memory. It
 * holds their number, then for each a name, its text length (negative for a
 * package) and its compiled code. Numbers have four bytes. */
static void add_modules(const unsigned char *bundle) {
    int count;
    memcpy(&count, bundle, 4);
    bundle += 4;
    struct _frozen *modules = calloc(count + 1, sizeof(struct _frozen));
    for (int i = 0; i < count; i++) {
        modules[i].name = (const char *)bundle;
        bundle += strlen(modules[i].name) + 1;
        memcpy(&modules[i].size, bundle, 4);
        if (modules[i].size < 0) {
            modules[i].size = -modules[i].size;
            modules[i].is_package = 1;
        }
        modules[i].code = bundle + 4;
        bundle += 4 + modules[i].size;
    }
    PyImport_FrozenModules = modules;
}

/* Start Python with the modules in ``bundle``. Returns 0 on success. */
EMSCRIPTEN_KEEPALIVE int start_python(const unsigned char *bundle) {
    PyImport_AppendInittab("PIL._imaging", PyInit__imaging);
    PyImport_AppendInittab("PIL._imagingft", PyInit__imagingft);
    PyImport_AppendInittab("PIL._imagingmath", PyInit__imagingmath);
    PyImport_AppendInittab("PIL._webp", PyInit__webp);
    add_modules(bundle);

    PyPreConfig preconfig;
    PyPreConfig_InitIsolatedConfig(&preconfig);
    preconfig.utf8_mode = 1;
    if (!check(Py_PreInitialize(&preconfig))) {
        return 1;
    }
    PyConfig config;
    PyConfig_InitIsolatedConfig(&config);
    config.site_import = 0;
    config.write_bytecode = 0;
    config.install_signal_handlers = 0;
    config.pathconfig_warnings = 0;
    config.optimization_level = 2;
    config.module_search_paths_set = 1;
    int ok = check(Py_InitializeFromConfig(&config));
    PyConfig_Clear(&config);
    if (!ok) {
        return 1;
    }

    PyObject *module = PyImport_ImportModule("web_render");
    if (module) {
        render = PyObject_GetAttrString(module, "render_request");
        Py_DECREF(module);
    }
    if (!render) {
        print_error();
        return 1;
    }
    return 0;
}

/* Free the last result once JavaScript has copied it. */
EMSCRIPTEN_KEEPALIVE void release_result(void) { Py_CLEAR(result); }

/* Keep bytes for result_data(). Returns their count, or -1 after an error. */
static Py_ssize_t keep(PyObject *bytes) {
    release_result();
    if (!bytes) {
        print_error();
        return -1;
    }
    result = bytes;
    return PyBytes_GET_SIZE(result);
}

/* Render a JSON request. Returns the byte count, or -1 after printing an error. */
EMSCRIPTEN_KEEPALIVE Py_ssize_t render_request(const char *request) {
    PyObject *text = PyUnicode_FromString(request);
    PyObject *bytes = text ? PyObject_CallOneArg(render, text) : NULL;
    Py_XDECREF(text);
    return keep(bytes);
}

EMSCRIPTEN_KEEPALIVE const char *result_data(void) { return PyBytes_AS_STRING(result); }

#ifdef AUDIT
/* Run Python source code that leaves some text in the variable ``output``. */
EMSCRIPTEN_KEEPALIVE Py_ssize_t run_source(const char *source) {
    PyObject *globals = PyModule_GetDict(PyImport_AddModule("__main__"));
    PyObject *done = PyRun_String(source, Py_file_input, globals, globals);
    Py_XDECREF(done);
    return keep(done ? PyUnicode_AsUTF8String(PyDict_GetItemString(globals, "output")) : NULL);
}
#endif
