package com.example.folder2;

public class HalfUpRoundingStrategy implements RoundingStrategy {

    @Override
    public int round(double value) {
        if (Double.isNaN(value) || Double.isInfinite(value)) {
            throw new IllegalArgumentException("Cannot round NaN or infinite value");
        }
        return (int) Math.floor(value + 0.5);
    }
}
