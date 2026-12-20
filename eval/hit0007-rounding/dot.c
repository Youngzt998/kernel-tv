// One archived 64x16 by 16x16 tile. Build with -ffp-contract=off.
// Explicit fmaf rounds only once. Control 2 deliberately rounds twice.
#include <float.h>
#include <fenv.h>
#include <math.h>
#include <stdint.h>

_Static_assert(sizeof(float) == 4 && FLT_RADIX == 2 && FLT_MANT_DIG == 24 &&
               FLT_MAX_EXP == 128 && FLT_EVAL_METHOD == 0, "need binary32");

int dot(const float *a, const float *b, const float *init, float *out, int control) {
    if (fegetround() != FE_TONEAREST) return 1;
    for (int i = 0; i < 64; ++i) {
        for (int j = 0; j < 16; ++j) {
            float acc = init[i*16+j];
            for (int s = 0; s < 16; ++s) {
                int k = control == 1 ? 15-s : s;
                float x = a[i*16+k], y = b[k*16+j];
                acc = control == 2 ? x*y + acc : fmaf(x, y, acc);
            }
            out[i*16+j] = acc;
        }
    }
    return 0;
}
