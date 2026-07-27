package com.example.folder2;

/**
 * Strategy for rounding monetary/calculation results.
 * Deliberately an interface: implementations can vary (bankers' rounding,
 * truncation, etc.) and Calculator should be tested against the contract,
 * not a specific implementation.
 */
public interface RoundingStrategy {

    /**
     * Rounds the given value according to this strategy's rule.
     * @throws IllegalArgumentException if value is NaN or infinite
     */
    int round(double value);
}
