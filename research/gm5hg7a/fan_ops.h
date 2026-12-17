/* SPDX-License-Identifier: (MIT OR GPL-2.0-or-later) */
/*
 * GM5HG7A bounded fan write validation.
 *
 * Protocol sources: tuxedocomputers/tuxedo-drivers, commit
 * a929f9ce143316b3b18d5f3fbf9cc54f0c1122e2,
 * src/uniwill_keyboard.h:1913-2128 and 2170-2201.
 *
 * The including core supplies hw_read(), hw_write(), hw_read_block(),
 * serialization, a 30-second restoration watchdog and temperature checks.
 * This file deliberately never treats mailbox addresses 0x1804/0x1809 as
 * ECRW/MMIO offsets. A mailbox transport is needed for those addresses.
 */
#ifndef NATIVE_FAN_OPS_H
#define NATIVE_FAN_OPS_H

#include <linux/errno.h>
#include <linux/string.h>
#include <linux/types.h>

struct fan_backup {
	bool saved;
	bool dirty;
	bool table_dirty;
	bool table_active;
	u8 ownership_0741;
	u8 mode_0751;
	u8 separate_07c5;
	u8 enable_07c6;
	u8 capability_078e;
	u8 table[0x60];
};

/* Return a transport error or a readback mismatch, never success by default. */
static int fan_write_checked(u16 addr, u8 value)
{
	int ret = -EIO;
	unsigned int attempt;
	u8 observed;

	for (attempt = 0; attempt < 3; ++attempt) {
		ret = hw_write(addr, value);
		if (ret)
			continue;
		ret = hw_read(addr, &observed);
		if (!ret && observed == value)
			return 0;
		if (!ret)
			ret = -EIO;
	}
	return ret;
}

/* Preserve all unrelated bits, including the pre-existing 0741.bit2. */
static int fan_update_checked(u16 addr, u8 mask, u8 value)
{
 int ret = -EIO;
 unsigned int attempt;
 u8 previous, observed;

 /* Re-read unrelated bits on every retry: firmware may update 0741.bit2
  * between an attempted write and its failed acknowledgement. */
 for (attempt = 0; attempt < 3; attempt++) {
  ret = hw_read(addr, &previous);
  if (ret) continue;
  ret = hw_write(addr, (previous & ~mask) | (value & mask));
  if (ret) continue;
  ret = hw_read(addr, &observed);
  if (!ret && (observed & mask) == (value & mask)) return 0;
  if (!ret) ret = -EIO;
 }
 return ret;
}

static int fan_capture(struct fan_backup *b)
{
	struct fan_backup next = {};
	int ret;

	if (b->saved)
		return 0;
	ret = hw_read(0x0741, &next.ownership_0741);
	if (ret)
		return ret;
	ret = hw_read(0x0751, &next.mode_0751);
	if (ret)
		return ret;
	ret = hw_read(0x07c5, &next.separate_07c5);
	if (ret)
		return ret;
	ret = hw_read(0x07c6, &next.enable_07c6);
	if (ret)
		return ret;
	ret = hw_read(0x078e, &next.capability_078e);
	if (ret)
		return ret;
	ret = hw_read_block(0x0f00, next.table, sizeof(next.table));
	if (ret)
		return ret;
	next.saved = true;
	*b = next;
	return 0;
}

/* The smallest upstream-defined fan actuation: ownership + full-speed bit. */
static int fan_apply_full(struct fan_backup *b)
{
	int ret = fan_capture(b);

	if (ret)
		return ret;
	b->dirty = true;
	return fan_update_checked(0x0751, 0x40, 0x40);
}

/*
 * Universal fan tables: one controlled temperature zone, plus high-temperature
 * fallback zones at full speed, as defined by upstream. Unlike upstream's
 * initialization to raw 1 (off), start at the requested bounded 30..100 percent.
 */
static int fan_apply(struct fan_backup *b, unsigned int cpu_percent,
		     unsigned int gpu_percent)
{
	u8 target[0x60] = {};
	unsigned int i;
	int ret;

	if (cpu_percent < 30 || cpu_percent > 100 ||
	    gpu_percent < 30 || gpu_percent > 100)
		return -EINVAL;
	ret = fan_capture(b);
	if (ret)
		return ret;
	if (!(b->capability_078e & 0x40))
		return -EOPNOTSUPP;

	b->dirty = true;
	ret = fan_update_checked(0x0751, 0x40, 0);
	if (ret)
		return ret;

	if (b->table_active) {
		ret = fan_write_checked(0x0f20, cpu_percent * 2);
		if (ret)
			return ret;
		return fan_write_checked(0x0f50, gpu_percent * 2);
	}

	/* Prepare an inactive table so no partially-written curve is selected. */
	b->table_dirty = true;
	ret = fan_update_checked(0x07c6, 0x04, 0);
	if (ret)
		return ret;
	ret = fan_update_checked(0x07c5, 0x80, 0x80);
	if (ret)
		return ret;

	target[0x00] = 115;
	target[0x10] = 0;
	target[0x20] = cpu_percent * 2;
	target[0x30] = 120;
	target[0x40] = 0;
	target[0x50] = gpu_percent * 2;
	for (i = 1; i < 16; ++i) {
		target[0x00 + i] = 116 + i;
		target[0x10 + i] = 115 + i;
		target[0x20 + i] = 200;
		target[0x30 + i] = 116 + i;
		target[0x40 + i] = 115 + i;
		target[0x50 + i] = 200;
	}
	for (i = 0; i < sizeof(target); ++i) {
		ret = fan_write_checked(0x0f00 + i, target[i]);
		if (ret)
			return ret;
	}
	ret = fan_update_checked(0x07c6, 0x04, 0x04);
	if (!ret)
		b->table_active = true;
	return ret;
}

/* Keep attempting independent restoration steps after an individual error. */
static int fan_restore(struct fan_backup *b)
{
	int first_error = 0, ret;
	bool table_disabled = false, table_restored = true;
	unsigned int i;

	if (!b->saved || !b->dirty)
		return 0;
	if (b->table_dirty) {
		ret = fan_update_checked(0x07c6, 0x04, 0);
		if (ret)
			first_error = ret;
		else
			table_disabled = true;
		if (table_disabled)
			b->table_active = false;
		ret = fan_update_checked(0x07c5, 0x80, 0);
		if (ret && !first_error)
			first_error = ret;
	}
	ret = fan_update_checked(0x0751, 0x40, 0);
	if (ret && !first_error)
		first_error = ret;

	if (b->table_dirty && table_disabled) {
		for (i = 0; i < sizeof(b->table); ++i) {
			ret = fan_write_checked(0x0f00 + i, b->table[i]);
			if (ret) {
				table_restored = false;
				if (!first_error)
					first_error = ret;
			}
		}
		if (table_restored) {
			ret = fan_update_checked(0x07c5, 0x80,
						 b->separate_07c5);
			if (ret && !first_error)
				first_error = ret;
			ret = fan_update_checked(0x07c6, 0x04,
						 b->enable_07c6);
			if (ret && !first_error)
				first_error = ret;
		}
	}
	ret = fan_update_checked(0x0751, 0x40, b->mode_0751);
	if (ret && !first_error)
		first_error = ret;
	/* Shared ownership is released only by the unified core. */
	if (!first_error) {
		b->dirty = false;
		b->saved = false;
		b->table_dirty = false;
		b->table_active = false;
	}
	return first_error;
}

#endif
