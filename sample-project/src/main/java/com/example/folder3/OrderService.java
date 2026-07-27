package com.example.folder3;

import com.example.folder1.Calculator;
import com.example.folder2.StringUtils;

/**
 * Deliberately depends on classes from two other packages (folder1, folder2)
 * so the dependency-resolution pipeline has something real to resolve:
 * generating good tests for buildReceiptLine()/isBulkOrder() requires knowing
 * what Calculator.multiply/isEven and StringUtils.isBlank/capitalize actually do.
 */
public class OrderService {

    private final Calculator calculator;
    private final StringUtils stringUtils;

    public OrderService(Calculator calculator, StringUtils stringUtils) {
        this.calculator = calculator;
        this.stringUtils = stringUtils;
    }

    public String buildReceiptLine(String customerName, int unitPrice, int quantity) {
        if (stringUtils.isBlank(customerName)) {
            throw new IllegalArgumentException("customerName must not be blank");
        }
        int total = calculator.multiply(unitPrice, quantity);
        String label = stringUtils.capitalize(customerName.trim());
        return label + ": " + total;
    }

    public boolean isBulkOrder(int quantity) {
        return calculator.isEven(quantity) && quantity >= 10;
    }
}
