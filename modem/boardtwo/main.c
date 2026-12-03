#define F_CPU 6000000UL
#include <avr/eeprom.h>
#include <avr/io.h>
#include <avr/pgmspace.h>
#include <util/delay.h>
#include <stdint.h>
#include "sms_list.h"

/*
 * Одноразовая отправка SMS через BGS2T, который уже сидит на UART платы.
 * ATmega8515 @ 6 MHz, 9600 8N1 — как в рабочей прошивке Board.
 *
 * Кабель USB-RS232 к компьютеру эта прошивка не использует.
 * На DB-9 меняются местами контакты 2 и 3 (TX/RX). Контакт 4 — это DTR,
 * его с 3 менять не нужно.
 *
 * Реле CON6/CON7/CON8 остаются выключенными. PD3..PD7 остаются HIGH,
 * как требует обвязка модема на этой плате.
 */

#define RELAY8 PC0
#define RELAY7 PC1
#define RELAY6 PC2
#define LCD_E  PC3
#define U2_OE  PC4
#define U3_OE  PC5

#define LCD_RS PA3
#define LCD_D4 PA4
#define LCD_D5 PA5
#define LCD_D6 PA6
#define LCD_D7 PA7

#define ATBUF_N 48
#define EE_VERSION 0
#define EE_INDEX   1

static char atbuf[ATBUF_N];

static void dms(uint16_t ms) {
    while (ms--) _delay_ms(1);
}

static void uart_init(void) {
    uint16_t u = (uint16_t)((F_CPU / (16UL * 9600UL)) - 1UL);
    UCSRB = 0;
    UBRRH = (uint8_t)(u >> 8);
    UBRRL = (uint8_t)u;
    UCSRB = (1 << RXEN) | (1 << TXEN);
    UCSRC = (1 << URSEL) | (1 << UCSZ1) | (1 << UCSZ0);
}

static uint8_t rx_ready(void) { return (UCSRA & (1 << RXC)) != 0; }
static void uart_putc(char c) { while (!(UCSRA & (1 << UDRE))); UDR = c; }
static void uart_puts_P(PGM_P p) { char c; while ((c = pgm_read_byte(p++))) uart_putc(c); }
static void flush_rx(void) { while (rx_ready()) (void)UDR; }

static uint8_t contains_P(PGM_P pat) {
    uint8_t i, j;
    char pc;
    for (i = 0; atbuf[i]; i++) {
        j = 0;
        for (;;) {
            pc = pgm_read_byte(pat + j);
            if (!pc) return 1;
            if (atbuf[i + j] != pc) break;
            j++;
        }
    }
    return 0;
}

static uint8_t read_for(uint16_t ms, PGM_P good, PGM_P bad) {
    uint16_t t;
    uint8_t n = 0;
    atbuf[0] = 0;
    for (t = 0; t < ms; t++) {
        while (rx_ready()) {
            uint8_t st = UCSRA, b = UDR;
            if (!(st & ((1 << FE) | (1 << DOR) | (1 << PE))) && n < ATBUF_N - 1) {
                atbuf[n++] = (char)b;
                atbuf[n] = 0;
            }
        }
        if (good && contains_P(good)) return 1;
        if (bad && contains_P(bad)) return 2;
        _delay_ms(1);
    }
    return 0;
}

static const char at_ok[] PROGMEM = "OK";
static const char at_ready[] PROGMEM = "READY";
static const char at_error[] PROGMEM = "ERROR";
static const char creg_home[] PROGMEM = ",1";
static const char creg_roam[] PROGMEM = ",5";

static uint8_t cmd_ok(PGM_P p, uint16_t ms) {
    flush_rx();
    uart_puts_P(p);
    uart_putc('\r');
    read_for(ms, at_ok, at_error);
    return contains_P(at_ok);
}

static void lcd_bus_out(void) {
    DDRA |= (1 << LCD_RS) | (1 << LCD_D4) | (1 << LCD_D5) | (1 << LCD_D6) | (1 << LCD_D7);
    DDRC |= (1 << LCD_E);
}

static void lpulse(void) {
    PORTC &= ~(1 << LCD_E);
    _delay_us(2);
    PORTC |= (1 << LCD_E);
    _delay_us(2);
    PORTC &= ~(1 << LCD_E);
    _delay_us(70);
}

static void l4(uint8_t n) {
    lcd_bus_out();
    if (n & 1) PORTA |= (1 << LCD_D4); else PORTA &= ~(1 << LCD_D4);
    if (n & 2) PORTA |= (1 << LCD_D5); else PORTA &= ~(1 << LCD_D5);
    if (n & 4) PORTA |= (1 << LCD_D6); else PORTA &= ~(1 << LCD_D6);
    if (n & 8) PORTA |= (1 << LCD_D7); else PORTA &= ~(1 << LCD_D7);
    lpulse();
}

static void lc(uint8_t c) {
    PORTA &= ~(1 << LCD_RS);
    l4(c >> 4);
    l4(c & 15);
    if (c == 1 || c == 2) _delay_ms(3);
}

static void ld(uint8_t c) {
    PORTA |= (1 << LCD_RS);
    l4(c >> 4);
    l4(c & 15);
}

static void linit1(void) {
    lcd_bus_out();
    PORTC &= ~(1 << LCD_E);
    PORTA &= ~(1 << LCD_RS);
    _delay_ms(60);
    l4(3); _delay_ms(6); l4(3); _delay_ms(2); l4(3); _delay_ms(2); l4(2);
    lc(0x28); lc(0x08); lc(1); lc(0x06); lc(0x0C);
}

static void linit(void) {
    PORTC |= (1 << U2_OE) | (1 << U3_OE);
    DDRC |= (1 << U2_OE) | (1 << U3_OE) | (1 << LCD_E);
    PORTC &= (uint8_t)~(1 << LCD_E);
    PORTA &= (uint8_t)~((1 << LCD_RS) | (1 << LCD_D4) | (1 << LCD_D5) | (1 << LCD_D6) | (1 << LCD_D7));
    DDRA |= (1 << LCD_RS) | (1 << LCD_D4) | (1 << LCD_D5) | (1 << LCD_D6) | (1 << LCD_D7);
    _delay_ms(300);
    linit1();
    _delay_ms(100);
    linit1();
}

static void lline_P(uint8_t row, PGM_P p) {
    uint8_t i = 0;
    char c;
    lc((uint8_t)(0x80 | (row ? 0x40 : 0)));
    while (i < 16 && (c = pgm_read_byte(p++))) { ld(c); i++; }
    while (i++ < 16) ld(' ');
}

static void screen_P(PGM_P a, PGM_P b) {
    lc(1);
    lline_P(0, a);
    lline_P(1, b);
}

static void put_dec(char *dst, uint16_t value, uint8_t width) {
    uint8_t i;
    for (i = width; i > 0; i--) {
        dst[i - 1] = (char)('0' + (value % 10U));
        value /= 10U;
    }
    dst[width] = 0;
}

static void screen_progress(PGM_P title, uint16_t index, uint16_t total, uint8_t done) {
    char line[8];
    uint8_t i;
    lc(1);
    lline_P(0, title);
    lc(0xC0);
    put_dec(line, index, 3);
    for (i = 0; i < 3; i++) ld(line[i]);
    ld('/');
    put_dec(line, total, 3);
    for (i = 0; i < 3; i++) ld(line[i]);
    if (done) {
        ld(' ');
        ld('D');
        ld('O');
        ld('N');
        ld('E');
        for (i = 12; i < 16; i++) ld(' ');
    } else {
        for (i = 7; i < 16; i++) ld(' ');
    }
}

static uint8_t text_ready(void) {
    return pgm_read_byte(sms_text_1) && pgm_read_byte(sms_text_2) && pgm_read_byte(sms_text_3);
}

static uint16_t load_index(void) {
    uint16_t index;
    if (eeprom_read_byte((const uint8_t *)EE_VERSION) != SMS_LIST_VERSION) {
        eeprom_update_byte((uint8_t *)EE_VERSION, SMS_LIST_VERSION);
        eeprom_update_word((uint16_t *)EE_INDEX, 0);
        return 0;
    }
    index = eeprom_read_word((const uint16_t *)EE_INDEX);
    if (index > SMS_JOB_COUNT) index = 0;
    return index;
}

static void save_index(uint16_t index) {
    eeprom_update_word((uint16_t *)EE_INDEX, index);
}

static void screen_try(PGM_P title, uint8_t n) {
    char digit;
    lc(1);
    lline_P(0, title);
    lc(0xC0);
    digit = (char)('0' + (n / 10U));
    ld(digit);
    digit = (char)('0' + (n % 10U));
    ld(digit);
    {
        uint8_t i;
        for (i = 2; i < 16; i++) ld(' ');
    }
}

static uint8_t modem_sms_init(void) {
    uint8_t i;
    uart_init();
    screen_P(PSTR("BOOT"), PSTR(""));
    for (i = 0; i < 6; i++) {
        flush_rx();
        dms(1000);
    }
    for (i = 1; i <= 12; i++) {
        screen_try(PSTR("AT"), i);
        if (cmd_ok(PSTR("AT"), 1000)) break;
        dms(500);
    }
    if (i > 12) {
        screen_P(PSTR("NO AT"), PSTR(""));
        return 0;
    }
    cmd_ok(PSTR("ATE0"), 1000);
    for (i = 1; i <= 15; i++) {
        screen_try(PSTR("SIM"), i);
        flush_rx();
        uart_puts_P(PSTR("AT+CPIN?\r"));
        if (read_for(1500, at_ready, 0) == 1) break;
        dms(1000);
    }
    if (i > 15) {
        screen_P(PSTR("NO SIM"), PSTR(""));
        return 0;
    }
    for (i = 1; i <= 30; i++) {
        screen_try(PSTR("REG"), i);
        flush_rx();
        uart_puts_P(PSTR("AT+CREG?\r"));
        read_for(1500, 0, 0);
        if (contains_P(creg_home) || contains_P(creg_roam)) break;
        dms(1000);
    }
    if (i > 30) {
        screen_P(PSTR("NO REG"), PSTR(""));
        return 0;
    }
    screen_P(PSTR("SMS"), PSTR("MODE"));
    if (!cmd_ok(PSTR("AT+CMGF=1"), 1500)) {
        screen_P(PSTR("NO SMS"), PSTR("MODE"));
        return 0;
    }
    cmd_ok(PSTR("AT+CSCS=\"GSM\""), 1500);
    return 1;
}

static PGM_P text_for(uint8_t part) {
    if (part == 0) return sms_text_1;
    if (part == 1) return sms_text_2;
    return sms_text_3;
}

static uint8_t send_job(uint16_t job) {
    uint16_t number = job / 3U;
    PGM_P text = text_for((uint8_t)(job % 3U));
    uint8_t attempt, k, got;

    for (attempt = 0; attempt < 2; attempt++) {
        flush_rx();
        uart_puts_P(PSTR("AT+CMGS=\"+7"));
        for (k = 0; k < 10; k++) {
            char c = pgm_read_byte(&sms_numbers[number][k]);
            if (!c) break;
            uart_putc(c);
        }
        uart_puts_P(PSTR("\"\r"));
        got = read_for(8000, PSTR(">"), PSTR("ERROR"));
        if (got != 1) {
            uart_putc(0x1B);
            dms(2000);
            continue;
        }
        uart_puts_P(text);
        uart_putc(0x1A);
        got = read_for(45000, PSTR("+CMGS:"), PSTR("ERROR"));
        if (got == 1) return 1;
        dms(3000);
    }
    return 0;
}

static void hold(PGM_P a, PGM_P b) {
    screen_P(a, b);
    for (;;) dms(1000);
}

int main(void) {
    uint16_t job;

    PORTC |= (1 << RELAY6) | (1 << RELAY7) | (1 << RELAY8);
    DDRC |= (1 << RELAY6) | (1 << RELAY7) | (1 << RELAY8);
    PORTC |= (1 << U2_OE) | (1 << U3_OE);
    DDRC |= (1 << U2_OE) | (1 << U3_OE);
    PORTD |= (1 << PD3) | (1 << PD4) | (1 << PD5) | (1 << PD6) | (1 << PD7);
    DDRD |= (1 << PD3) | (1 << PD4) | (1 << PD5) | (1 << PD6) | (1 << PD7);
    DDRD &= ~(1 << PD2);
    PORTD &= ~(1 << PD2);

    linit();
    screen_P(PSTR("SMS"), PSTR("BOARD"));
    dms(800);

    if (!SMS_NUMBER_COUNT) hold(PSTR("NO LIST"), PSTR("sms_list.h"));
    if (!text_ready()) hold(PSTR("NO TEXT"), PSTR("sms_list.h"));

    job = load_index();
    if (job >= SMS_JOB_COUNT) hold(PSTR("DONE"), PSTR("LIST SENT"));

    for (;;) {
        if (modem_sms_init()) break;
        dms(5000);
    }

    while (job < SMS_JOB_COUNT) {
        uint16_t number = (uint16_t)(SMS_ORIGIN + job / 3U);
        screen_progress(PSTR("SEND"), number, SMS_LIST_TOTAL, 0);
        if (!send_job(job)) {
            screen_progress(PSTR("E12 SMS"), number, SMS_LIST_TOTAL, 0);
            for (;;) dms(1000);
        }
        job++;
        save_index(job);
        if ((job % 3U) == 0U) screen_progress(PSTR("DONE"), (uint16_t)(SMS_ORIGIN + job / 3U - 1U), SMS_LIST_TOTAL, 1);
        dms(6000);
    }

    screen_progress(PSTR("DONE"), SMS_LIST_TOTAL, SMS_LIST_TOTAL, 1);
    for (;;) dms(1000);
}
