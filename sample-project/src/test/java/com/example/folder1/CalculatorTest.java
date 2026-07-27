package com.example.folder1;

import com.example.folder2.HalfUpRoundingStrategy;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
import com.example.folder2.RoundingStrategy;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

public class CalculatorTest {

    private final Calculator calculator = new Calculator(new HalfUpRoundingStrategy());

    @Test
    public void testAdd() {
        assertEquals(5, calculator.add(2, 3));
    }

    @Test
    public void testSubtract() {
        assertEquals(1, calculator.subtract(3, 2));
    }

        @Test
        public void testMultiply() {
            assertEquals(12, calculator.multiply(3, 4));
        }

        @Test
        public void testDivide() {
            assertEquals(5, calculator.divide(10, 2));
        }

        @Test
        public void testDivideByZero() {
            IllegalArgumentException exception = assertThrows(
                IllegalArgumentException.class,
                () -> calculator.divide(10, 0)
            );
            assertEquals("Cannot divide by zero", exception.getMessage());
        }

        @Test
        public void testIsEven() {
            assertTrue(calculator.isEven(4));
            assertFalse(calculator.isEven(5));
        }

        @Test
        public void testApplyDiscountAndRound() {
            RoundingStrategy mockStrategy = mock(RoundingStrategy.class);
            Calculator calc = new Calculator(mockStrategy);
            when(mockStrategy.round(80.0)).thenReturn(80);

            int result = calc.applyDiscountAndRound(100.0, 0.20);

            assertEquals(80, result);
            verify(mockStrategy).round(80.0);
        }
}
