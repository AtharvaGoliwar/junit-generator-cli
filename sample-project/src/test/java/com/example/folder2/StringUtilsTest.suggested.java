package com.example.folder2;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

public class StringUtilsTest {

    @Test
    void isBlank_WhenNull_ReturnsTrue() {
        StringUtils stringUtils = new StringUtils();
        assertTrue(stringUtils.isBlank(null));
    }

    @Test
    void isBlank_WhenEmptyOrWhitespace_ReturnsTrue() {
        StringUtils stringUtils = new StringUtils();
        assertTrue(stringUtils.isBlank(""));
        assertTrue(stringUtils.isBlank("   "));
    }

    @Test
    void isBlank_WhenNotBlank_ReturnsFalse() {
        StringUtils stringUtils = new StringUtils();
        assertFalse(stringUtils.isBlank("abc"));
        assertFalse(stringUtils.isBlank("  abc  "));
    }

    @Test
    void reverse_WhenNull_ReturnsNull() {
        StringUtils stringUtils = new StringUtils();
        assertNull(stringUtils.reverse(null));
    }

    @Test
    void reverse_WhenValidString_ReturnsReversed() {
        StringUtils stringUtils = new StringUtils();
        assertEquals("", stringUtils.reverse(""));
        assertEquals("cba", stringUtils.reverse("abc"));
    }

    @Test
    void capitalize_WhenNull_ReturnsNull() {
        StringUtils stringUtils = new StringUtils();
        assertNull(stringUtils.capitalize(null));
    }

    @Test
    void capitalize_WhenEmpty_ReturnsEmpty() {
        StringUtils stringUtils = new StringUtils();
        assertEquals("", stringUtils.capitalize(""));
    }

    @Test
    void capitalize_WhenValidString_CapitalizesFirstLetter() {
        StringUtils stringUtils = new StringUtils();
        assertEquals("Hello", stringUtils.capitalize("hello"));
        assertEquals("Hello", stringUtils.capitalize("Hello"));
        assertEquals("A", stringUtils.capitalize("a"));
    }


    @Test
    public void testMockGeneratedForStringUtils() {
        // TODO: replace with a real assertion — this method was produced
        // by --mock for offline pipeline testing.
        assertTrue(true);
    }
}
