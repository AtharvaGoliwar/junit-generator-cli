package com.example.folder2;

public class StringUtils {

    public boolean isBlank(String s) {
        return s == null || s.trim().isEmpty();
    }

    public String reverse(String s) {
        if (s == null) {
            return null;
        }
        return new StringBuilder(s).reverse().toString();
    }

    public String capitalize(String s) {
        if (s == null || s.isEmpty()) {
            return s;
        }
        return Character.toUpperCase(s.charAt(0)) + s.substring(1);
    }
}
