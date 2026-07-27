package com.example.folder1;

import com.example.folder2.RoundingStrategy;

public class Calculator {

    private final RoundingStrategy roundingStrategy;

    public Calculator(RoundingStrategy roundingStrategy) {
        this.roundingStrategy = roundingStrategy;
    }

    public int add(int a, int b) {
        return a + b;
    }

    public int subtract(int a, int b) {
        return a - b;
    }

    public int multiply(int a, int b) {
        return a * b;
    }

    public int divide(int a, int b) {
        if (b == 0) {
            throw new IllegalArgumentException("Cannot divide by zero");
        }
        return a / b;
    }

    public boolean isEven(int n) {
        return n % 2 == 0;
    }

    public int applyDiscountAndRound(double amount, double discountRate) {
        double discounted = amount * (1 - discountRate);
        return roundingStrategy.round(discounted);
    }
}

