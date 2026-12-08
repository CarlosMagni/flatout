/* string.h - target build only (-Istartup): the toolchain has no libc; implemented in startup.c. */
#ifndef STRING_H
#define STRING_H

#include <stddef.h>

void *memcpy(void *d, const void *s, size_t n);
void *memmove(void *d, const void *s, size_t n);
void *memset(void *d, int c, size_t n);
int memcmp(const void *a, const void *b, size_t n);

#endif
