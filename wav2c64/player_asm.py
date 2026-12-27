"""ACME source code of the C64 player.

One common frame (BASIC start line, PAL/NTSC and SID detection, screen
texts, keys) plus one playback engine per method:

    d418     4-bit samples through the volume register $D418 (NMI)
    mahoney  8-bit samples, every value selects one of 256 $D418 settings
             with three DC voices and the filter (Mahoney table, NMI)
    oscdac   8-bit samples through the waveform DAC of voice 3
             ("SounDemoN" method, cycle exact loop)
    mozer    Mozer compressed speech, decoded while playing (NMI + ring)

The file can be assembled with ACME (``acme name.asm``) or with the
built-in assembler in :mod:`wav2c64.asm6502`; both produce the same PRG.
"""

from . import APP_NAME, VERSION, AUTHOR
from . import sidtables
from .mozer import LEVEL_TABLE
from .sidconst import (MAHONEY_SETUP, OSC_PERIOD_PAL, OSC_PERIOD_NTSC, OSC_SPAN,
                       METHODS)

MACHINE_AUTO, MACHINE_PAL, MACHINE_NTSC = 0, 1, 2
SID_AUTO, SID_6581, SID_8580 = 0, 1, 2

METHOD_TEXT = {
    "d418": "4-bit $d418",
    "mahoney": "8-bit mahoney table",
    "oscdac": "8-bit oscillator dac",
    "mozer": "mozer speech",
}
NMI_MIN = {"d418": 75, "mahoney": 47, "mozer": 110, "oscdac": 0}

_HEAD = r"""; =====================================================================
;  {app} {version} - C64 sample player for the ACME cross assembler
;  Author: {author}
;
;  Method: {method_title}
{method_doc}
;
;  Build:   acme {name}.asm          -> {name}.prg
;  Start:   LOAD"{name_upper}",8   and   RUN
;  Keys:    SPACE = play again / restart     Q = quit to BASIC
;
;  The sample data is included from "{name}.txt" (!byte lines).
;  The screen is switched off while playing (exact timing, cleaner sound).
; =====================================================================

!cpu 6510
!to "{name}.prg", cbm

; ---------------- settings -------------------------------------------
MACHINE   = {machine}      ; 0 = auto detect, 1 = PAL, 2 = NTSC
SID_MODEL = {sid}      ; 0 = auto detect, 1 = 6581, 2 = 8580
LOOP      = {loop}      ; 0 = play once, 1 = loop until SPACE or Q

CLOCK_PAL  = 985248     ; CPU clock PAL  (Hz)
CLOCK_NTSC = 1022727    ; CPU clock NTSC (Hz)

; ---------------- zero page ------------------------------------------
ptr       = $fb         ; pointer ($fb/$fc)
phase     = $fd         ; 0 = high nibble next, 1 = low nibble next
done      = $fe         ; 1 when the sample has ended
is8580    = $02         ; 0 = 6581, 1 = 8580
isntsc    = $f7         ; 0 = PAL, 1 = NTSC

; ---------------- hardware -------------------------------------------
VIC_CTRL   = $d011
VIC_RASTER = $d012
VIC_SPRITES = $d015
SID        = $d400
SID_VOL    = $d418
SID_OSC3   = $d41b
CIA1_PRA   = $dc00
CIA1_PRB   = $dc01
CIA2_TA    = $dd04
CIA2_ICR   = $dd0d
CIA2_CRA   = $dd0e
NMI_VEC    = $fffa
CHROUT     = $ffd2
STATUS     = $0400 + 12 * 40    ; status line on screen (row 12)
STATUS_COL = $d800 + 12 * 40

KEY_SPACE  = $10        ; keyboard row 7, bit 4
KEY_Q      = $40        ; keyboard row 7, bit 6

; ---------------- BASIC line: 10 SYS2061 -----------------------------
* = $0801
        !word basic_end, 10
        !byte $9e
        !pet "2061"
        !byte 0
basic_end:
        !word 0

; ---------------- main program ($080d) -------------------------------
start:
        sei
        lda #MACHINE            ; ---- PAL or NTSC? ----
        bne machine_fixed
        jsr detect_ntsc
        jmp machine_known
machine_fixed:
        cmp #MACHINE_NTSC_ID    ; C = 1 -> NTSC
        lda #0
        rol
        sta isntsc
machine_known:
        lda #SID_MODEL          ; ---- which SID? ----
        bne sid_fixed
        jsr detect_sid
        jmp sid_known
sid_fixed:
        cmp #SID_8580_ID        ; C = 1 -> 8580
        lda #0
        rol
        sta is8580
sid_known:
        lda #<msg_title         ; ---- screen text (KERNAL still on) ----
        ldy #>msg_title
        jsr print
        lda #<msg_6581
        ldy #>msg_6581
        ldx is8580
        beq print_sid
        lda #<msg_8580
        ldy #>msg_8580
print_sid:
        jsr print
        lda #<msg_pal
        ldy #>msg_pal
        ldx isntsc
        beq print_machine
        lda #<msg_ntsc
        ldy #>msg_ntsc
print_machine:
        jsr print
        lda #<msg_keys
        ldy #>msg_keys
        jsr print
        jsr prepare             ; method specific preparation

        sei
        lda #$35                ; BASIC + KERNAL ROM off, I/O on
        sta $01                 ; -> NMI vector at $fffa is RAM
        lda #<nmi_dummy         ; RESTORE key: no effect
        sta NMI_VEC
        lda #>nmi_dummy
        sta NMI_VEC+1

play:
        ldx #0                  ; status: playing
        jsr show_status
        jsr wait_release
        jsr screen_off
        jsr sid_init
        jsr engine_play         ; A: 0 = finished, 1 = SPACE, 2 = Q
        pha
        jsr screen_on
        pla
        cmp #1
        beq play
        cmp #2
        beq quit

finished:                       ; ---- sample has ended ----
        ldx #STATUS_DONE
        jsr show_status
        jsr wait_release
end_wait:
        jsr read_keys
        and #KEY_Q
        bne quit
        jsr read_keys
        and #KEY_SPACE
        beq end_wait
        jmp play                ; SPACE: play again

quit:
        jsr stop_nmi
        ldx #$18                ; silence the SID
        lda #0
quit_sid:
        sta SID,x
        dex
        bpl quit_sid
        lda #$0f                ; normal volume for BASIC
        sta SID_VOL
        ldx #STATUS_QUIT
        jsr show_status
        jsr wait_release
        lda #$37                ; ROMs back on
        sta $01
        cli
        rts                     ; back to BASIC (RUN plays again)

; ---------------- subroutines ----------------------------------------
print:                          ; print 0-terminated text at A/Y
        sta ptr
        sty ptr+1
        ldy #0
print_loop:
        lda (ptr),y
        beq print_end
        jsr CHROUT
        iny
        bne print_loop
print_end:
        rts

show_status:                    ; X = offset of a 40 char status text
        ldy #0
status_loop:
        lda status_texts,x
        sta STATUS,y
        lda #1                  ; white
        sta STATUS_COL,y
        inx
        iny
        cpy #40
        bne status_loop
        rts

read_keys:                      ; A = pressed keys of row 7 (SPACE, Q)
        lda #$7f
        sta CIA1_PRA
        lda CIA1_PRB
        eor #$ff
        and #KEY_SPACE + KEY_Q
        rts

wait_release:                   ; wait until SPACE and Q are released
        jsr read_keys
        bne wait_release
        ldx #0                  ; short debounce delay
        ldy #20
release_delay:
        dex
        bne release_delay
        dey
        bne release_delay
        rts

screen_off:                     ; no bad lines -> exact timing
        lda #0
        sta VIC_SPRITES
        lda VIC_CTRL
        and #$ef
        sta VIC_CTRL
so_wait1:                       ; wait for the next frame, then the
        bit VIC_CTRL            ; display is really off
        bpl so_wait1
so_wait2:
        bit VIC_CTRL
        bmi so_wait2
        rts

screen_on:
        lda VIC_CTRL
        ora #$10
        sta VIC_CTRL
        rts

start_nmi:                      ; CIA 2 timer A -> NMI at the sample rate
        lda #<nmi
        sta NMI_VEC
        lda #>nmi
        sta NMI_VEC+1
        lda #$7f                ; all CIA 2 interrupts off
        sta CIA2_ICR
        lda CIA2_ICR            ; acknowledge pending ones
        lda isntsc
        bne timer_ntsc
        lda #<TIMER_PAL
        sta CIA2_TA
        lda #>TIMER_PAL
        sta CIA2_TA+1
        jmp timer_set
timer_ntsc:
        lda #<TIMER_NTSC
        sta CIA2_TA
        lda #>TIMER_NTSC
        sta CIA2_TA+1
timer_set:
        lda #$81                ; timer A -> NMI
        sta CIA2_ICR
        lda #$11                ; load + start timer A, continuous
        sta CIA2_CRA
        rts

stop_nmi:
        lda #$7f                ; no more NMIs from CIA 2
        sta CIA2_ICR
        lda #0
        sta CIA2_CRA            ; stop timer A
        lda CIA2_ICR            ; acknowledge
        lda #<nmi_dummy
        sta NMI_VEC
        lda #>nmi_dummy
        sta NMI_VEC+1
        rts

nmi_wait:                       ; while an NMI engine plays. The NMI
        lda done                ; checks the keys itself, so this loop
        beq nmi_wait            ; has only short instructions (low jitter)
        jsr stop_nmi
        lda done                ; 1 = finished, 2 = SPACE, 3 = Q
        sec
        sbc #1                  ; A: 0 = finished, 1 = SPACE, 2 = Q
        rts

nmi_keys:                       ; in the NMI: SPACE/Q pressed -> done = 2/3
        lda #$7f                ; (Z = 1: no key)
        sta CIA1_PRA
        lda CIA1_PRB
        and #KEY_SPACE + KEY_Q
        cmp #KEY_SPACE + KEY_Q
        beq nk_none
        and #KEY_Q
        beq nk_q
        lda #2
        bne nk_set
nk_q:   lda #3
nk_set: sta done
        lda #$7f                ; no more NMIs
        sta CIA2_ICR
        lda #0                  ; Z = 0: key
nk_none:
        rts

nmi_dummy:
        rti

sid_clear:
        ldx #$18
        lda #0
sc_loop:
        sta SID,x
        dex
        bpl sc_loop
        rts

sid_delay:                      ; about 10 ms (envelopes / DC settle)
        ldx #0
        ldy #8
sd_loop:
        dex
        bne sd_loop
        dey
        bne sd_loop
        rts

vol_glide:                      ; volume 0 -> 8 in about 25 ms (no "plop")
        ldx #0
vg_loop:
        stx SID_VOL
        ldy #0
vg_wait:
        dey
        bne vg_wait
        dey
vg_wait2:
        dey
        bne vg_wait2
        inx
        cpx #9
        bne vg_loop
        rts

digi_boost:                     ; 8580: DC on all voices for $d418 digis
        lda is8580
        beq db_done
        lda #$ff                ; sustain/release max for all 3 voices
        sta SID+$06
        sta SID+$0d
        sta SID+$14
        lda #$49                ; pulse + test bit + gate: a constant DC
        sta SID+$04             ; level on all 3 voices which $d418 then
        sta SID+$0b             ; modulates -> the 8580 gets the volume
        sta SID+$12             ; "click" the 6581 has by itself
        jsr sid_delay
db_done:
        rts

;----------------------------------------------------------------------
; PAL/NTSC detection: find the last raster line. PAL ends at line 311
; ($37 in $d012), NTSC at line 261/262 ($05/$06).
;----------------------------------------------------------------------
detect_ntsc:
dn_line:
        lda VIC_RASTER
dn_same:
        cmp VIC_RASTER
        beq dn_same
        bmi dn_line
        cmp #$20                ; C = 1 -> PAL
        lda #0
        rol
        eor #1                  ; A = 1 -> NTSC
        sta isntsc
        rts

;----------------------------------------------------------------------
; SID detection via oscillator 3: set the test bit, start a sawtooth and
; read $d41b at once. The 6581 delivers the value one cycle late (-> 3),
; the 8580 does not (-> 2). Measured 8 times on raster line 0 (border,
; no bad lines), majority vote.
;----------------------------------------------------------------------
detect_sid:
        lda #0
        sta is8580              ; counts 8580 results
        ldy #8
ds_try:
ds_wait1:
        lda VIC_RASTER
        beq ds_wait1
ds_wait2:
        lda VIC_RASTER
        bne ds_wait2
        lda #$ff
        sta SID+$12             ; test bit on (oscillator 3 stopped)
        sta SID+$0e             ; voice 3 frequency = $ffff
        sta SID+$0f
        lda #$20                ; sawtooth, test bit off -> runs
        sta SID+$12
        lda SID_OSC3            ; read oscillator 3
        lsr                     ; C = 1 -> 6581, C = 0 -> 8580
        bcs ds_next
        inc is8580
ds_next:
        dey
        bne ds_try
        lda #0
        sta SID+$12
        lda is8580              ; at least 5 of 8 -> 8580
        cmp #5
        lda #0
        rol
        sta is8580
        rts
"""

# ---------------------------------------------------------------- engines
_D418 = r"""
; =====================================================================
; Engine: 4-bit samples through $D418, one NMI per sample
; =====================================================================
prepare:
        rts

sid_init:
        jsr sid_clear
        jsr digi_boost
        jmp vol_glide

engine_play:
        lda #<sample_start
        sta ptr
        lda #>sample_start
        sta ptr+1
        lda #0
        sta phase
        sta done
        jsr start_nmi
        jmp nmi_wait

nmi:
        pha
        tya
        pha
        lda CIA2_ICR            ; acknowledge NMI
        ldy #0
        lda (ptr),y
        ldy phase
        bne nmi_low
        lsr                     ; high nibble
        lsr
        lsr
        lsr
        sta SID_VOL
        iny                     ; Y = 1
        sty phase
        pla
        tay
        pla
        rti
nmi_low:
        and #$0f                ; low nibble
        nop                     ; same cycle as the high nibble write
        bit $ea
        sta SID_VOL
        dey                     ; Y = 0
        sty phase
        inc ptr                 ; next byte
        bne nmi_check
        inc ptr+1
        jsr nmi_keys            ; every 512 samples: keys
        bne nmi_exit
nmi_check:
        lda ptr
        cmp #<sample_end
        bne nmi_exit
        lda ptr+1
        cmp #>sample_end
        bne nmi_exit
        lda #LOOP               ; end reached
        beq nmi_stop
        lda #<sample_start      ; loop: start again
        sta ptr
        lda #>sample_start
        sta ptr+1
        jmp nmi_exit
nmi_stop:
        lda #$7f                ; no more NMIs
        sta CIA2_ICR
        lda #1
        sta done
nmi_exit:
        pla
        tay
        pla
        rti
"""

_PREPARE_LUT = r"""
;----------------------------------------------------------------------
; Translate the linear 8-bit samples (128 = silence) once into register
; values for the detected SID, in place (lut_6581 / lut_8580).
;----------------------------------------------------------------------
prepare:
        lda prepared            ; already done (RUN again)?
        bne prep_done
        lda #<lut_6581
        ldy #>lut_6581
        ldx is8580
        beq prep_table
        lda #<lut_8580
        ldy #>lut_8580
prep_table:
        sta pr_lut+1
        sty pr_lut+2
        lda #>lut_from
        sta pr_src+2
        sta pr_dst+2
        ldy #0
pr_loop:
pr_src: ldx lut_from,y
pr_lut: lda lut_6581,x
pr_dst: sta lut_from,y
        iny
        bne pr_loop
        inc pr_src+2
        inc pr_dst+2
        lda pr_src+2
        cmp #>lut_to
        bne pr_loop
        ldx #128                ; register value of "silence"
        lda pr_lut+1
        sta pr_sil+1
        lda pr_lut+2
        sta pr_sil+2
pr_sil: lda lut_6581,x
        sta silence
        lda #1
        sta prepared
prep_done:
        rts

prepared: !byte 0
silence:  !byte 0
"""

_MAHONEY = r"""
; =====================================================================
; Engine: 8-bit samples, Mahoney table method (one NMI per sample)
;
; All three voices give a constant DC level (pulse + test bit, envelope
; at maximum), voices 1+2 go through the filter. Each write to $D418
; (volume, filter mode bits, voice 3 off) then selects one of 256
; analogue levels. The levels are not linear: lut_6581 / lut_8580 map a
; linear 8-bit sample to the $D418 value with the nearest level (after
; Pex "Mahoney" Tufvesson, "Musik Run/Stop", 2014; levels measured with
; the reSIDfp emulation).
; =====================================================================
{prepare}
sid_init:
        jsr sid_clear
{setup}
        jsr sid_delay
        lda pr_lut+1            ; table of the detected SID
        sta sr_lut+1
        lda pr_lut+2
        sta sr_lut+2
        ldx #0                  ; soft start: glide from the lowest level
sr_loop:                        ; to silence (about 30 ms, no "plop")
sr_lut: lda lut_6581,x
        sta SID_VOL
        ldy #45
sr_wait:
        dey
        bne sr_wait
        inx
        cpx #129
        bne sr_loop
        rts

engine_play:
        lda #<sample_start
        sta nmi_ptr+1
        lda #>sample_start
        sta nmi_ptr+2
        lda #0
        sta done
        jsr start_nmi
        jmp nmi_wait

nmi:
        sta nmi_a+1
        lda CIA2_ICR            ; acknowledge NMI
nmi_ptr:
        lda sample_start        ; (address is changed while playing)
        sta SID_VOL
        inc nmi_ptr+1
        beq nmi_page
nmi_a:  lda #0
        rti
nmi_page:                       ; every 256 samples
        inc nmi_ptr+2
        lda nmi_ptr+2
        cmp #>sample_end
        beq nmi_end
        jsr nmi_keys
        jmp nmi_a
nmi_end:
        lda #LOOP
        beq nmi_stop
        lda #>sample_start      ; loop
        sta nmi_ptr+2
        bne nmi_a
nmi_stop:
        lda #$7f
        sta CIA2_ICR
        lda #1
        sta done
        jmp nmi_a
"""

_OSC = r"""
; =====================================================================
; Engine: 8-bit samples through the waveform DAC of voice 3
; ("SounDemoN" method). Per sample, cycle exact (screen off):
;   $d412 = $11   triangle on  -> the DAC shows the ramped value
;   $d412 = $01   waveform off -> the DAC holds it
;   $d412 = $09   test bit     -> oscillator back to 0
;   $d40f = v     frequency v*256 for the next sample
;   $d412 = $01   oscillator ramps up for {ramp} cycles
; The 6581 waveform DAC is not linear, lut_6581 corrects it.
; PAL: {period_pal} cycles per sample, NTSC: {period_ntsc}.
; =====================================================================
{prepare}
sid_init:
        jsr sid_clear
        lda #$00                ; voice 3: attack 0 / decay 0
        sta SID+$13
        lda #$f0                ; sustain 15 / release 0
        sta SID+$14
        lda #$09                ; test bit + gate
        sta SID+$12
        lda #$0f                ; volume 15, no filter
        sta SID_VOL
        jsr sid_delay
        rts

engine_play:
        lda #<osc_ramp_in       ; soft start: ramp page before the data
        sta op_smp+1
        sta on_smp+1
        lda #>osc_ramp_in
        sta op_smp+2
        sta on_smp+2
        ldx #$01
        ldy #$09
        lda isntsc
        bne ep_ntsc
        jmp op_loop
ep_ntsc:
        jmp on_loop

{loop_pal}
{loop_ntsc}
osc_end:
        lda #LOOP
        beq osc_fin
        lda #>sample_start      ; loop
        sta op_smp+2
        sta on_smp+2
        ldx #$01
        ldy #$09
        lda isntsc
        bne oe_ntsc
        jmp op_loop
oe_ntsc:
        jmp on_loop
osc_fin:
        lda #$08                ; voice 3 off
        sta SID+$12
        lda #0
        rts
osc_key:
        and #KEY_Q              ; A = row 7 (active low)
        beq osc_q
        lda #$08
        sta SID+$12
        lda #1                  ; SPACE
        rts
osc_q:
        lda #$08
        sta SID+$12
        lda #2
        rts

nmi:                            ; (not used by this method)
        rti
"""

_OSC_LOOP = r"""
        !align 127, 0, $ea      ; no page crossing inside the loop
{p}_loop:                        ; ---- {name}: {period} cycles per sample
        lda #$11
        sta SID+$12             ; +0  triangle on: output
        stx SID+$12             ; +4  hold
        sty SID+$12             ; +8  test bit: reset
{p}_smp: lda sample_start        ; (address is changed while playing)
        sta SID+$0f             ; +16 frequency for the next sample
        stx SID+$12             ; +20 ramp starts
        inc {p}_smp+1
        beq {p}_page
{delay_main}
        jmp {p}_loop
{p}_page:                        ; every 256 samples, same cycle count
        inc {p}_smp+2
        lda {p}_smp+2
        cmp #>OSC_END
        beq {p}_end
        lda #$7f
        sta CIA1_PRA
        lda CIA1_PRB
        and #KEY_SPACE + KEY_Q
        cmp #KEY_SPACE + KEY_Q
        bne {p}_key
{delay_page}
        jmp {p}_loop
{p}_end:
        jmp osc_end
{p}_key:
        jmp osc_key
"""

_MOZER = r"""
; =====================================================================
; Engine: Mozer compressed speech. The main program decodes the stream
; into a 256 byte ring buffer, the NMI plays one level per sample.
;
; Stream records (ends with 0):
;   $c0+n            silence, n*32 samples
;   $80+n s a0 ...   unvoiced: n*16 samples 2-bit DPCM (codes only)
;   $40+n L s a0 ... voiced period of L samples, played n times,
;                    L/4 values stored (a0 + codes), mirrored around the
;                    centre, the rest of the period is silence
;   $00+n L s a0 ... the same with L/2 values stored
; DPCM: idx = ((prev & 2) << 1) | code, acc += delta[idx] with
;   delta = -3s,-s,0,s, -s,0,s,3s   (S14001A / DigiTalker style)
; =====================================================================
rd      = mn_rd+1               ; ring read index (inside the NMI code)
wr      = $f9                   ; ring write index (decoder)
acc     = $fa                   ; DPCM value
pmask   = $fc                   ; (prev & 2) << 1

prepare:
        rts

sid_init:
        jsr sid_clear
        jsr digi_boost
        jmp vol_glide

engine_play:
        lda #<sample_start
        sta getb+1
        lda #>sample_start
        sta getb+2
        lda #0
        sta rd
        sta wr
        sta done
        jsr start_nmi
mz_record:
        jsr read_keys           ; keys between the records
        beq mz_nokey
        and #KEY_Q
        bne mz_quit
        jsr stop_nmi
        lda #1
        rts
mz_quit:
        jsr stop_nmi
        lda #2
        rts
mz_nokey:
        jsr getb
        bne mz_type
        jmp mz_end
mz_type:
        tax
        and #$3f
        sta count
        txa
        and #$c0
        cmp #$c0
        bne mz_t2
        jmp mz_silence
mz_t2:
        cmp #$80
        bne mz_t3
        jmp mz_raw
mz_t3:
        sta vtype               ; $40 = quarter, $00 = half period

; ---- voiced period ---------------------------------------------------
        jsr getb                ; L
        sta plen
        jsr getb                ; s
        jsr set_deltas
        jsr getb                ; a0
        sta acc
        lda plen
        lsr
        sta pcent               ; centre = L/2
        ldx vtype
        beq mz_half
        lsr
mz_half:
        sta qn                  ; Q values
        ldy acc                 ; q[0]
        lda level,y
        sta qbuf
        lda #0
        sta pmask
        lda #1
        sta vx                  ; write index into qbuf
        lda qn                  ; code bytes = (Q-1+3)/4
        clc
        adc #2
        lsr
        lsr
        sta vbytes
        beq mz_vdec_done
mz_vbyte:                       ; 4 codes per byte (tables as for unvoiced)
        jsr getb
        tax
        lda c0,x
        ora pmask
        tay
{voiced_codes}
        lda pm3,x
        sta pmask
        dec vbytes
        bne mz_vbyte
mz_vdec_done:
        lda pcent               ; lead = centre - (Q-1)
        sec
        sbc qn
        clc
        adc #1
        sta lead
        lda qn                  ; tail = L - lead - (2Q-1)
        asl
        sec
        sbc #1
        clc
        adc lead
        sta tmp
        lda plen
        sec
        sbc tmp
        sta tail
mz_vrep:
        ldx lead                ; silence before
        jsr emit_sil
        ldx qn                  ; q[Q-1] .. q[1]
mz_vdown:
        dex
        beq mz_vup0
        lda qbuf,x
        ldy wr
        sta ring,y
        iny
mz_vw1: cpy rd
        beq mz_vw1
        sty wr
        bne mz_vdown            ; (always)
mz_vup0:
        ldx #0                  ; q[0] .. q[Q-1]
mz_vup:
        lda qbuf,x
        ldy wr
        sta ring,y
        iny
mz_vw2: cpy rd
        beq mz_vw2
        sty wr
        inx
        cpx qn
        bne mz_vup
        ldx tail                ; silence after
        jsr emit_sil
        dec count
        bne mz_vrep
        jmp mz_record

; ---- silence -----------------------------------------------------------
mz_silence:
        ldx #32
        jsr emit_sil
        dec count
        bne mz_silence
        jmp mz_record

; ---- unvoiced: plain DPCM, 4 codes per byte ----------------------------
; idx of the codes 1..3 of a byte only depend on the byte itself
; (tables c0, i1, i2, i3), code 0 uses the last code of the byte before
; (pm3). About 52 cycles per sample.
mz_raw:
        jsr getb                ; s
        jsr set_deltas
        jsr getb                ; a0 (start value, not played)
        sta acc
        lda #0
        sta pmask
        lda count               ; n*4 code bytes
        asl
        asl
        sta count
mz_rbyte:
        jsr getb
        tax
        lda c0,x                ; code 0
        ora pmask
        tay
        lda acc
        clc
        adc deltas,y
        sta acc
        tay
        lda level,y
        ldy wr
        sta ring,y
        iny
mz_rw0: cpy rd
        beq mz_rw0
        sty wr
{raw_codes}
        lda pm3,x
        sta pmask
        dec count
        beq mz_rdone
        jmp mz_rbyte
mz_rdone:
        jmp mz_record

; ---- end of the stream -------------------------------------------------
mz_end:
        lda rd                  ; wait until the ring is empty
        cmp wr
        bne mz_end
        jsr stop_nmi
        lda #LOOP
        beq mz_fin
        jmp engine_play
mz_fin:
        lda #0
        rts

; ---- helpers -----------------------------------------------------------
getb:   lda sample_start        ; next stream byte (address changes)
        inc getb+1
        bne getb_done
        inc getb+2
getb_done:
        cmp #0
        rts

set_deltas:                     ; A = s -> deltas[0..7]
        sta deltas+3
        sta deltas+6
        sta tmp
        asl
        clc
        adc tmp
        sta deltas+7            ; 3s
        eor #$ff
        clc
        adc #1
        sta deltas+0            ; -3s
        lda tmp
        eor #$ff
        clc
        adc #1
        sta deltas+1            ; -s
        sta deltas+4
        lda #0
        sta deltas+2
        sta deltas+5
        rts

emit_sil:                       ; X = number of silent samples
        cpx #0
        beq es_done
        lda #8
es_loop:
        ldy wr
        sta ring,y
        iny
es_wait:
        cpy rd
        beq es_wait
        sty wr
        dex
        bne es_loop
es_done:
        rts

nmi:
        sta mn_a+1
        lda CIA2_ICR            ; acknowledge NMI
        lda rd
        cmp wr
        beq mn_a                ; ring empty: keep the level
mn_rd:  lda ring                ; low byte = read index
        sta SID_VOL
        inc rd
mn_a:   lda #0
        rti

count:  !byte 0
vtype:  !byte 0
plen:   !byte 0
pcent:  !byte 0
qn:     !byte 0
lead:   !byte 0
tail:   !byte 0
tmp:    !byte 0
vx:     !byte 0
vbytes: !byte 0
deltas: !fill 8, 0
pm_tab: !byte 0, 0, 4, 4
qbuf:   !fill 132, 0
        !align 255, 0, 0
ring:   !fill 256, 8
level:                          ; DPCM value -> $D418 level (rounded)
{level_table}
{code_tables}
"""

_VOICED_CODE0 = r"""        lda acc                 ; code 0
        clc
        adc deltas,y
        sta acc
        tay
        lda level,y
        ldy vx
        sta qbuf,y
        inc vx"""

_VOICED_CODE = r"""        ldy i{k},x               ; code {k}
        lda acc
        clc
        adc deltas,y
        sta acc
        tay
        lda level,y
        ldy vx
        sta qbuf,y
        inc vx"""

_RAW_CODE = r"""        ldy i{k},x               ; code {k}
        lda acc
        clc
        adc deltas,y
        sta acc
        tay
        lda level,y
        ldy wr
        sta ring,y
        iny
mz_rw{k}: cpy rd
        beq mz_rw{k}
        sty wr"""

_TAIL = r"""
; ---------------- texts ----------------------------------------------
msg_title:
        !byte 147, 5            ; clear screen, white
        !pet "{title}", 13
        !byte 154               ; light blue
        !pet "{subtitle}", 13, 13, 0
msg_6581:
        !pet "sid:     6581", 13, 0
msg_8580:
        !pet "sid:     8580", 13, 0
msg_pal:
        !pet "machine: pal", 13, 0
msg_ntsc:
        !pet "machine: ntsc", 13, 0
msg_keys:
        !pet "method:  {method_text}", 13, 13
        !pet "space = play again   q = quit", 13, 0

status_texts:
        !scr "playing...                              "
        !scr "finished. space = play again, q = quit  "
        !scr "bye!                                    "
STATUS_DONE = 40
STATUS_QUIT = 80
{tables}
; ---------------- sample data ----------------------------------------
{data}
; ---------------- calculations / checks ------------------------------
MACHINE_NTSC_ID = 2
SID_8580_ID     = 2
TIMER_PAL  = CLOCK_PAL DIV SAMPLE_RATE - 1
TIMER_NTSC = CLOCK_NTSC DIV SAMPLE_RATE - 1

!if sample_end > $d000 {{
        !error "Sample too big: the data must end below $D000."
}}
!if TIMER_PAL < {nmi_min} {{
        !error "Sample rate too high for the NMI routine."
}}
"""

_DATA_PLAIN = """sample_start:
        !source "{name}.txt"
sample_end:
"""

_DATA_PAGED = """        !align 255, 0, 0
sample_start:                   ; (page aligned, whole pages)
        !source "{name}.txt"
sample_end:
lut_from = sample_start         ; translated by "prepare"
lut_to   = sample_end
"""

_DATA_OSC = """        !align 255, 0, 0
{ramp_in}
sample_start:                   ; (page aligned, whole pages)
        !source "{name}.txt"
sample_end:
{ramp_out}
osc_ramp_end:
lut_from = osc_ramp_in          ; translated by "prepare"
lut_to   = osc_ramp_end
!if LOOP {{
OSC_END = sample_end
}} else {{
OSC_END = osc_ramp_end
}}
!if osc_ramp_end > $d000 {{
        !error "Sample too big: the data must end below $D000."
}}
"""

_DOC = {
    "d418": ";  4-bit samples (2 per byte, high nibble first) through the SID\n"
            ";  volume register $D418. The sample clock is an NMI from CIA 2\n"
            ";  timer A, so the sample rate is exact. 8580: digi boost.",
    "mahoney": ";  8-bit samples (1 per byte). Every sample selects one of 256\n"
               ";  $D418 settings (volume + filter mode + voice 3 off) with three\n"
               ";  DC voices: Mahoney table method. NMI from CIA 2 timer A.",
    "oscdac": ";  8-bit samples (1 per byte) through the waveform DAC of voice 3\n"
              ";  (SounDemoN method), cycle exact loop, about 11.7 kHz.",
    "mozer": ";  Mozer compressed speech (pitch periods made zero-phase and\n"
             ";  mirrored, 2-bit DPCM), decoded while playing. Output through\n"
             ";  $D418 (4-bit), NMI from CIA 2 timer A. 8580: digi boost.",
}


def _delay(cycles):
    """ACME lines that take exactly *cycles* cycles (>= 2)."""
    if cycles < 2:
        raise ValueError("delay too short")
    lines = []
    if cycles & 1:
        lines.append("        bit $ea                 ; 3 cycles")
        cycles -= 3
    lines += ["        nop"] * (cycles // 2)
    return "\n".join(lines)


def _bytes(name, values, comment=""):
    out = ["%s:%s" % (name, ("  ; " + comment) if comment else "")]
    for i in range(0, len(values), 16):
        out.append("        !byte " + ",".join("$%02x" % v for v in values[i:i + 16]))
    return "\n".join(out)


def _osc_loop(prefix, name, period):
    # normal path: from after "beq" (not taken) to the jmp: period - 37
    d_main = period - 37
    # page path: 30 cycles of work, 3 for the taken beq, 3 for the jmp
    d_page = period - 37 - 1 - 30
    return _OSC_LOOP.format(p=prefix, name=name, period=period,
                            delay_main=_delay(d_main), delay_page=_delay(d_page))


def _clip_pet(text, width=38):
    """Keep only characters that look right in the C64 upper case font."""
    allowed = "abcdefghijklmnopqrstuvwxyz0123456789 .,:;-+()/!?'#=_"
    out = "".join(c for c in text.lower() if c in allowed)
    return out[:width]


def make_player_source(name, machine=MACHINE_AUTO, sid=SID_AUTO, loop=False,
                       title=None, method="d418"):
    """Return the ACME source of the player for project *name*."""
    if method not in METHODS:
        raise ValueError("unknown method %r" % method)
    tables = ""
    data = _DATA_PLAIN
    if method == "d418":
        engine = _D418
    elif method == "mahoney":
        setup = "\n".join("        lda #$%02x\n        sta SID+$%02x" % (v, r)
                          for r, v in MAHONEY_SETUP)
        engine = _MAHONEY.format(prepare=_PREPARE_LUT, setup=setup)
        tables = "\n" + _bytes("lut_6581", sidtables.MAHONEY_LUT_6581,
                               "sample -> $d418, 6581") + "\n" + \
            _bytes("lut_8580", sidtables.MAHONEY_LUT_8580, "sample -> $d418, 8580") + "\n"
        data = _DATA_PAGED
    elif method == "oscdac":
        engine = _OSC.format(prepare=_PREPARE_LUT, ramp=OSC_PERIOD_PAL - OSC_SPAN,
                             period_pal=OSC_PERIOD_PAL, period_ntsc=OSC_PERIOD_NTSC,
                             loop_pal=_osc_loop("op", "PAL", OSC_PERIOD_PAL),
                             loop_ntsc=_osc_loop("on", "NTSC", OSC_PERIOD_NTSC))
        tables = "\n" + _bytes("lut_6581", sidtables.OSC_LUT_6581,
                               "sample -> oscillator, 6581") + "\n" + \
            _bytes("lut_8580", sidtables.OSC_LUT_8580, "sample -> oscillator, 8580") + "\n"
        ramp_in = [1 + (127 * i) // 255 for i in range(256)]
        data = _DATA_OSC.format(name=name,
                                ramp_in=_bytes("osc_ramp_in", ramp_in, "soft start"),
                                ramp_out=_bytes("osc_ramp_out", ramp_in[::-1], "soft end"))
    else:
        lt = "\n".join("        !byte " + ",".join("%d" % v for v in LEVEL_TABLE[i:i + 16])
                       for i in range(0, 256, 16))
        code = [[(b >> (6 - 2 * k)) & 3 for k in range(4)] for b in range(256)]
        ct = "\n".join([
            _bytes("c0", [c[0] for c in code], "code 0 of a byte"),
            _bytes("i1", [((c[0] & 2) << 1) | c[1] for c in code], "idx of code 1"),
            _bytes("i2", [((c[1] & 2) << 1) | c[2] for c in code], "idx of code 2"),
            _bytes("i3", [((c[2] & 2) << 1) | c[3] for c in code], "idx of code 3"),
            _bytes("pm3", [(c[3] & 2) << 1 for c in code], "pmask after the byte")])
        raw = "\n".join(_RAW_CODE.format(k=k) for k in (1, 2, 3))
        voiced = "\n".join([_VOICED_CODE0] + [_VOICED_CODE.format(k=k) for k in (1, 2, 3)])
        engine = _MOZER.replace("{raw_codes}", raw).replace("{voiced_codes}", voiced)
        engine = engine.format(level_table=lt, code_tables=ct)
    t = _clip_pet(title if title else name, 38)
    fields = dict(
        app=APP_NAME, version=VERSION, author=AUTHOR,
        name=name, name_upper=name.upper(),
        machine=int(machine), sid=int(sid), loop=1 if loop else 0,
        title=t,
        subtitle=_clip_pet("%s %s sample player" % (APP_NAME, VERSION), 38),
        method_title=METHOD_TEXT[method], method_doc=_DOC[method],
        method_text=METHOD_TEXT[method], tables=tables,
        nmi_min=NMI_MIN[method],
    )
    fields["data"] = data if method == "oscdac" else data.format(name=name)
    head = _HEAD.format(**fields)
    tail = _TAIL.format(**fields)
    return head + engine + tail
