package com.example.folder3;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;
import com.example.folder1.Calculator;
import com.example.folder2.StringUtils;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

public class OrderServiceTest {

    @Test
    void buildReceiptLine_blankCustomerName_throwsIllegalArgumentException() {
        Calculator calculator = mock(Calculator.class);
        StringUtils stringUtils = mock(StringUtils.class);
        OrderService orderService = new OrderService(calculator, stringUtils);

        when(stringUtils.isBlank("   ")).thenReturn(true);

        IllegalArgumentException exception = assertThrows(
            IllegalArgumentException.class,
            () -> orderService.buildReceiptLine("   ", 10, 2)
        );

        assertEquals("customerName must not be blank", exception.getMessage());
        verify(stringUtils).isBlank("   ");
        verifyNoInteractions(calculator);
    }

    @Test
    void buildReceiptLine_validCustomerName_returnsFormattedReceiptLine() {
        Calculator calculator = mock(Calculator.class);
        StringUtils stringUtils = mock(StringUtils.class);
        OrderService orderService = new OrderService(calculator, stringUtils);

        when(stringUtils.isBlank("  alice  ")).thenReturn(false);
        when(calculator.multiply(15, 3)).thenReturn(45);
        when(stringUtils.capitalize("alice")).thenReturn("Alice");

        String result = orderService.buildReceiptLine("  alice  ", 15, 3);

        assertEquals("Alice: 45", result);
        verify(stringUtils).isBlank("  alice  ");
        verify(calculator).multiply(15, 3);
        verify(stringUtils).capitalize("alice");
    }

    @Test
    void isBulkOrder_evenQuantityAndTenOrMore_returnsTrue() {
        Calculator calculator = mock(Calculator.class);
        StringUtils stringUtils = mock(StringUtils.class);
        OrderService orderService = new OrderService(calculator, stringUtils);

        when(calculator.isEven(10)).thenReturn(true);

        boolean result = orderService.isBulkOrder(10);

        assertTrue(result);
        verify(calculator).isEven(10);
    }

    @Test
    void isBulkOrder_oddQuantityAndTenOrMore_returnsFalse() {
        Calculator calculator = mock(Calculator.class);
        StringUtils stringUtils = mock(StringUtils.class);
        OrderService orderService = new OrderService(calculator, stringUtils);

        when(calculator.isEven(11)).thenReturn(false);

        boolean result = orderService.isBulkOrder(11);

        assertFalse(result);
        verify(calculator).isEven(11);
    }

    @Test
    void isBulkOrder_evenQuantityAndLessThanTen_returnsFalse() {
        Calculator calculator = mock(Calculator.class);
        StringUtils stringUtils = mock(StringUtils.class);
        OrderService orderService = new OrderService(calculator, stringUtils);

        when(calculator.isEven(8)).thenReturn(true);

        boolean result = orderService.isBulkOrder(8);

        assertFalse(result);
        verify(calculator).isEven(8);
    }

}
