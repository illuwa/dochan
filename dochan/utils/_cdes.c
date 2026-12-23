/* FIPS-46 DES key schedule and ECB block cipher; HWP legacy open password.
 * Tables are the spec's permutations and substitution boxes. Not constant time. */
#define Py_LIMITED_API 0x03090000
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <string.h>

static const uint8_t IPT[64] = {
    58, 50, 42, 34, 26, 18, 10, 2, 60, 52, 44, 36, 28, 20, 12, 4,
    62, 54, 46, 38, 30, 22, 14, 6, 64, 56, 48, 40, 32, 24, 16, 8,
    57, 49, 41, 33, 25, 17, 9, 1, 59, 51, 43, 35, 27, 19, 11, 3,
    61, 53, 45, 37, 29, 21, 13, 5, 63, 55, 47, 39, 31, 23, 15, 7};
static const uint8_t FPT[64] = {
    40, 8, 48, 16, 56, 24, 64, 32, 39, 7, 47, 15, 55, 23, 63, 31,
    38, 6, 46, 14, 54, 22, 62, 30, 37, 5, 45, 13, 53, 21, 61, 29,
    36, 4, 44, 12, 52, 20, 60, 28, 35, 3, 43, 11, 51, 19, 59, 27,
    34, 2, 42, 10, 50, 18, 58, 26, 33, 1, 41, 9, 49, 17, 57, 25};
static const uint8_t ET[48] = {
    32, 1, 2, 3, 4, 5, 4, 5, 6, 7, 8, 9, 8, 9, 10, 11,
    12, 13, 12, 13, 14, 15, 16, 17, 16, 17, 18, 19, 20, 21, 20, 21,
    22, 23, 24, 25, 24, 25, 26, 27, 28, 29, 28, 29, 30, 31, 32, 1};
static const uint8_t PT[32] = {
    16, 7, 20, 21, 29, 12, 28, 17, 1, 15, 23, 26, 5, 18, 31, 10,
    2, 8, 24, 14, 32, 27, 3, 9, 19, 13, 30, 6, 22, 11, 4, 25};
static const uint8_t PC1T[56] = {
    57, 49, 41, 33, 25, 17, 9, 1, 58, 50, 42, 34, 26, 18, 10, 2,
    59, 51, 43, 35, 27, 19, 11, 3, 60, 52, 44, 36, 63, 55, 47, 39,
    31, 23, 15, 7, 62, 54, 46, 38, 30, 22, 14, 6, 61, 53, 45, 37,
    29, 21, 13, 5, 28, 20, 12, 4};
static const uint8_t PC2T[48] = {
    14, 17, 11, 24, 1, 5, 3, 28, 15, 6, 21, 10, 23, 19, 12, 4,
    26, 8, 16, 7, 27, 20, 13, 2, 41, 52, 31, 37, 47, 55, 30, 40,
    51, 45, 33, 48, 44, 49, 39, 56, 34, 53, 46, 42, 50, 36, 29, 32};
static const uint8_t SHIFTS[16] = {
    1, 1, 2, 2, 2, 2, 2, 2, 1, 2, 2, 2, 2, 2, 2, 1};

/* S-boxes in row 00·01·10·11 order (FIPS-46 §5.2), flattened row*16+col. */
static const uint8_t SBOX[8][64] = {
    {14, 4, 13, 1, 2, 15, 11, 8, 3, 10, 6, 12, 5, 9, 0, 7,
     0, 15, 7, 4, 14, 2, 13, 1, 10, 6, 12, 11, 9, 5, 3, 8,
     4, 1, 14, 8, 13, 6, 2, 11, 15, 12, 9, 7, 3, 10, 5, 0,
     15, 12, 8, 2, 4, 9, 1, 7, 5, 11, 3, 14, 10, 0, 6, 13},
    {15, 1, 8, 14, 6, 11, 3, 4, 9, 7, 2, 13, 12, 0, 5, 10,
     3, 13, 4, 7, 15, 2, 8, 14, 12, 0, 1, 10, 6, 9, 11, 5,
     0, 14, 7, 11, 10, 4, 13, 1, 5, 8, 12, 6, 9, 3, 2, 15,
     13, 8, 10, 1, 3, 15, 4, 2, 11, 6, 7, 12, 0, 5, 14, 9},
    {10, 0, 9, 14, 6, 3, 15, 5, 1, 13, 12, 7, 11, 4, 2, 8,
     13, 7, 0, 9, 3, 4, 6, 10, 2, 8, 5, 14, 12, 11, 15, 1,
     13, 6, 4, 9, 8, 15, 3, 0, 11, 1, 2, 12, 5, 10, 14, 7,
     1, 10, 13, 0, 6, 9, 8, 7, 4, 15, 14, 3, 11, 5, 2, 12},
    {7, 13, 14, 3, 0, 6, 9, 10, 1, 2, 8, 5, 11, 12, 4, 15,
     13, 8, 11, 5, 6, 15, 0, 3, 4, 7, 2, 12, 1, 10, 14, 9,
     10, 6, 9, 0, 12, 11, 7, 13, 15, 1, 3, 14, 5, 2, 8, 4,
     3, 15, 0, 6, 10, 1, 13, 8, 9, 4, 5, 11, 12, 7, 2, 14},
    {2, 12, 4, 1, 7, 10, 11, 6, 8, 5, 3, 15, 13, 0, 14, 9,
     14, 11, 2, 12, 4, 7, 13, 1, 5, 0, 15, 10, 3, 9, 8, 6,
     4, 2, 1, 11, 10, 13, 7, 8, 15, 9, 12, 5, 6, 3, 0, 14,
     11, 8, 12, 7, 1, 14, 2, 13, 6, 15, 0, 9, 10, 4, 5, 3},
    {12, 1, 10, 15, 9, 2, 6, 8, 0, 13, 3, 4, 14, 7, 5, 11,
     10, 15, 4, 2, 7, 12, 9, 5, 6, 1, 13, 14, 0, 11, 3, 8,
     9, 14, 15, 5, 2, 8, 12, 3, 7, 0, 4, 10, 1, 13, 11, 6,
     4, 3, 2, 12, 9, 5, 15, 10, 11, 14, 1, 7, 6, 0, 8, 13},
    {4, 11, 2, 14, 15, 0, 8, 13, 3, 12, 9, 7, 5, 10, 6, 1,
     13, 0, 11, 7, 4, 9, 1, 10, 14, 3, 5, 12, 2, 15, 8, 6,
     1, 4, 11, 13, 12, 3, 7, 14, 10, 15, 6, 8, 0, 5, 9, 2,
     6, 11, 13, 8, 1, 4, 10, 7, 9, 5, 0, 15, 14, 2, 3, 12},
    {13, 2, 8, 4, 6, 15, 11, 1, 10, 9, 3, 14, 5, 0, 12, 7,
     1, 15, 13, 8, 10, 3, 7, 4, 12, 5, 6, 11, 0, 14, 9, 2,
     7, 11, 4, 1, 9, 12, 14, 2, 0, 6, 10, 13, 15, 3, 5, 8,
     2, 1, 14, 7, 4, 10, 8, 13, 15, 12, 9, 0, 3, 5, 6, 11}};

/* bit `table[i]` (1-based, MSB first) of `value` moves to output bit i. */
static uint64_t permute_bits(uint64_t value, const uint8_t *table, int count, int in_bits) {
    uint64_t out = 0;
    for (int i = 0; i < count; ++i)
        out = (out << 1) | ((value >> (in_bits - table[i])) & 1);
    return out;
}

static uint32_t rotl28(uint32_t value, int shift) {
    return shift ? (uint32_t)(((value << shift) | (value >> (28 - shift))) & 0x0FFFFFFFu) : value;
}

static void des_expand(const uint8_t *key, uint64_t *rk) {
    uint64_t material = 0;
    for (int i = 0; i < 8; ++i) material = (material << 8) | key[i];
    uint64_t chosen = permute_bits(material, PC1T, 56, 64);
    uint32_t c = (uint32_t)(chosen >> 28);
    uint32_t d = (uint32_t)(chosen & 0x0FFFFFFFu);
    for (int i = 0; i < 16; ++i) {
        c = rotl28(c, SHIFTS[i]);
        d = rotl28(d, SHIFTS[i]);
        rk[i] = permute_bits(((uint64_t)c << 28) | d, PC2T, 48, 56);
    }
}

static uint32_t f_round(uint32_t right, uint64_t round_key) {
    uint64_t mixed = permute_bits(right, ET, 48, 32) ^ round_key;
    uint32_t substituted = 0;
    for (int i = 0; i < 8; ++i) {
        unsigned six = (unsigned)((mixed >> (42 - 6 * i)) & 0x3F);
        unsigned row = (((six >> 5) & 1u) << 1) | (six & 1u);
        unsigned col = (six >> 1) & 0xFu;
        substituted = (substituted << 4) | SBOX[i][row * 16 + col];
    }
    return (uint32_t)permute_bits(substituted, PT, 32, 32);
}

static void des_cipher(uint64_t *out, const uint8_t in[8], const uint64_t *rk, int decrypt) {
    uint64_t block = 0;
    for (int i = 0; i < 8; ++i) block = (block << 8) | in[i];
    block = permute_bits(block, IPT, 64, 64);
    uint32_t left = (uint32_t)(block >> 32);
    uint32_t right = (uint32_t)(block & 0xFFFFFFFFu);
    for (int i = 0; i < 16; ++i) {
        uint32_t mixed = left ^ f_round(right, rk[decrypt ? 15 - i : i]);
        left = right;
        right = mixed;
    }
    /* Preoutput is R16||L16; FP reverses IP. */
    *out = permute_bits(((uint64_t)right << 32) | left, FPT, 64, 64);
}

/* No "#" formats: see the note in _caes.c (3.10-3.12 runtime binding). */
static int bytes_arg(PyObject *o, const char **p, Py_ssize_t *n) {
    if (!PyBytes_Check(o)) { PyErr_SetString(PyExc_TypeError, "a bytes object is required"); return -1; }
    return PyBytes_AsStringAndSize(o, (char **)p, n);
}

static PyObject *des_block(PyObject *self, PyObject *args) {
    PyObject *input_obj, *keys_obj;
    const char *input, *keys;
    Py_ssize_t n, k;
    int decrypt;
    (void)self;
    if (!PyArg_ParseTuple(args, "OOi", &input_obj, &keys_obj, &decrypt)) return NULL;
    if (bytes_arg(input_obj, &input, &n) < 0 || bytes_arg(keys_obj, &keys, &k) < 0) return NULL;
    if (n != 8 || k != 96) {
        PyErr_SetString(PyExc_ValueError, "Invalid DES block or round keys"); return NULL;
    }
    uint64_t rk[16];
    for (int i = 0; i < 16; ++i) {
        uint64_t subkey = 0;
        for (int j = 0; j < 6; ++j) subkey = (subkey << 8) | (uint8_t)keys[6 * i + j];
        rk[i] = subkey;
    }
    uint64_t out;
    des_cipher(&out, (const uint8_t *)input, rk, decrypt);
    uint8_t result[8];
    for (int i = 0; i < 8; ++i) result[i] = (uint8_t)(out >> (56 - 8 * i));
    return PyBytes_FromStringAndSize((const char *)result, 8);
}

static PyObject *des_crypt(PyObject *self, PyObject *args) {
    PyObject *key_obj, *data_obj;
    const char *key, *data;
    Py_ssize_t k, n;
    int decrypt;
    (void)self;
    if (!PyArg_ParseTuple(args, "OOi", &key_obj, &data_obj, &decrypt)) return NULL;
    if (bytes_arg(key_obj, &key, &k) < 0 || bytes_arg(data_obj, &data, &n) < 0) return NULL;
    if (k != 8 || n % 8) {
        PyErr_SetString(PyExc_ValueError, "Invalid DES key or data length"); return NULL;
    }
    PyObject *result = PyBytes_FromStringAndSize(NULL, n);
    if (!result) return NULL;
    char *out = PyBytes_AsString(result);
    if (!out) { Py_DECREF(result); return NULL; }
    uint64_t rk[16];
    des_expand((const uint8_t *)key, rk);
    for (Py_ssize_t pos = 0; pos < n; pos += 8) {
        uint64_t value;
        des_cipher(&value, (const uint8_t *)data + pos, rk, decrypt);
        for (int i = 0; i < 8; ++i) out[pos + i] = (char)(uint8_t)(value >> (56 - 8 * i));
    }
    /* Erase the stack key schedule; volatile stores cannot be optimized away. */
    volatile uint64_t *wipe = rk;
    for (int i = 0; i < 16; ++i) wipe[i] = 0;
    return result;
}

static PyMethodDef methods[] = {
    {"block", des_block, METH_VARARGS, "DES with an expanded standard key schedule."},
    {"crypt", des_crypt, METH_VARARGS, "DES ECB without padding."},
    {NULL, NULL, 0, NULL}
};
static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_cdes", NULL, -1, methods, NULL, NULL, NULL, NULL
};
PyMODINIT_FUNC PyInit__cdes(void) { return PyModule_Create(&module); }
