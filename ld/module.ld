/*
 * SPDX-License-Identifier: BSD-2-Clause
 * Copyright (c) 2026, James R Kane
 *
 * Three-segment W^X ELF64 ET_DYN linker script for native Vestra `.ko`
 * loadable kernel modules across amd64, arm64, and riscv64
 * (Track K1, docs/lld/module-linking.md).
 */

ENTRY(vb_ko_entry)

PHDRS
{
  rodata  PT_LOAD FILEHDR PHDRS FLAGS(4);
  text    PT_LOAD FLAGS(5);
  data    PT_LOAD FLAGS(6);
  dynamic PT_DYNAMIC FLAGS(6);
}

SECTIONS
{
  . = SIZEOF_HEADERS;

  .hash     : { *(.hash) } :rodata
  .dynsym   : { *(.dynsym) }
  .dynstr   : { *(.dynstr) }
  .rela.dyn : { *(.rela.dyn .rela.*) }
  .rela.plt : { *(.rela.plt) }
  .vb_module : ALIGN(8) {
    __vb_module_desc = .;
    KEEP(*(.vb_module))
  }
  .rodata : { *(.rodata .rodata.* .srodata .srodata.*) }
  .note.gnu.build-id : { KEEP(*(.note.gnu.build-id)) }

  . = ALIGN(4096);
  .text : {
    *(.plt .plt.*)
    *(.text .text.*)
  } :text

  . = ALIGN(4096);
  .dynamic : { *(.dynamic) } :data :dynamic
  .data : {
    *(.data.rel.ro .data.rel.ro.*)
    *(.got .got.plt)
    *(.data .data.*)
    *(.sdata .sdata.*)
  } :data
  .bss : {
    *(.sbss .sbss.*)
    *(.bss .bss.*)
    *(COMMON)
  }
  . = ALIGN(4096);

  /DISCARD/ : {
    *(.eh_frame)
    *(.note.GNU-stack)
  }

  .comment           0 : { *(.comment) }
  .llvm_addrsig      0 : { *(.llvm_addrsig) }
  .riscv.attributes  0 : { *(.riscv.attributes) }
  .debug_abbrev      0 : { *(.debug_abbrev) }
  .debug_addr        0 : { *(.debug_addr) }
  .debug_aranges     0 : { *(.debug_aranges) }
  .debug_info        0 : { *(.debug_info) }
  .debug_line        0 : { *(.debug_line) }
  .debug_line_str    0 : { *(.debug_line_str) }
  .debug_loc         0 : { *(.debug_loc) }
  .debug_loclists    0 : { *(.debug_loclists) }
  .debug_names       0 : { *(.debug_names) }
  .debug_ranges      0 : { *(.debug_ranges) }
  .debug_rnglists    0 : { *(.debug_rnglists) }
  .debug_str         0 : { *(.debug_str) }
  .debug_str_offsets 0 : { *(.debug_str_offsets) }
  .debug_frame       0 : { *(.debug_frame) }
  .symtab            0 : { *(.symtab) }
  .shstrtab          0 : { *(.shstrtab) }
  .strtab            0 : { *(.strtab) }
}
