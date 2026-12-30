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

/* Start Python with /app.zip as its only library. Returns 0 on success. */
EMSCRIPTEN_KEEPALIVE int start_python(void) {
    PyImport_AppendInittab("PIL._imaging", PyInit__imaging);
    PyImport_AppendInittab("PIL._imagingft", PyInit__imagingft);
    PyImport_AppendInittab("PIL._imagingmath", PyInit__imagingmath);
    PyImport_AppendInittab("PIL._webp", PyInit__webp);

    /* The bundle holds only the UTF-8 codec. */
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
    int ok = check(PyConfig_SetString(&config, &config.prefix, L"/")) &&
             check(PyConfig_SetString(&config, &config.exec_prefix, L"/")) &&
             check(PyConfig_SetString(&config, &config.executable, L"/python")) &&
             check(PyWideStringList_Append(&config.module_search_paths, L"/app.zip")) &&
             check(Py_InitializeFromConfig(&config));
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
        PyErr_Print();
        return 1;
    }
    return 0;
}

/* Render a JSON request. Returns the byte count, or -1 after printing an error. */
EMSCRIPTEN_KEEPALIVE Py_ssize_t render_request(const char *request) {
    Py_CLEAR(result);
    result = PyObject_CallFunction(render, "s", request);
    if (!result || !PyBytes_Check(result)) {
        PyErr_Print();
        Py_CLEAR(result);
        return -1;
    }
    return PyBytes_GET_SIZE(result);
}

EMSCRIPTEN_KEEPALIVE const char *result_data(void) {
    return result ? PyBytes_AS_STRING(result) : NULL;
}

/* Free the last result once JavaScript has copied it. */
EMSCRIPTEN_KEEPALIVE void release_result(void) { Py_CLEAR(result); }
