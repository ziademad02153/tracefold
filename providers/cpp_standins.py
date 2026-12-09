"""Built-in stand-ins for vendor headers a project uses but does not contain (common for driver libraries and for
projects that do not commit the vendor SDK). Declarations only: every function becomes a controllable fake, and
peripheral pointers point at host memory that the harness maps at the real register addresses."""
import re

NEWLIB_ANSI = r'''/* Tracefold stand-in for newlib's _ansi.h (ARM GCC toolchains). */
#pragma once
#ifdef __cplusplus
#define _BEGIN_STD_C extern "C" {
#define _END_STD_C }
#else
#define _BEGIN_STD_C
#define _END_STD_C
#endif
#ifndef _PARAMS
#define _PARAMS(params) params
#endif
#ifndef _EXFUN
#define _EXFUN(name, proto) name proto
#endif
#ifndef _CONST
#define _CONST const
#endif
'''

_PINS = '\n'.join(f'#define GPIO_PIN_{n} ((uint16_t)0x{1 << n:04X}U)' for n in range(16))
_PORTS = '\n'.join(f'#define GPIO{p} ((GPIO_TypeDef *)(0x40020000UL + 0x400UL * {i}))' for i, p in enumerate('ABCDEFGHIJK'))
_CLOCKS = '\n'.join(f'#define __HAL_RCC_{name}_CLK_ENABLE() do {{ }} while (0)\n#define __HAL_RCC_{name}_CLK_DISABLE() do {{ }} while (0)'
                    for name in [f'GPIO{p}' for p in 'ABCDEFGHIJK'] + [f'USART{n}' for n in (1, 2, 3, 6)] + [f'UART{n}' for n in (4, 5, 7, 8)]
                    + [f'I2C{n}' for n in (1, 2, 3)] + [f'SPI{n}' for n in (1, 2, 3, 4, 5)] + [f'TIM{n}' for n in range(1, 15)]
                    + ['ADC1', 'ADC2', 'ADC3', 'DMA1', 'DMA2', 'PWR', 'SYSCFG', 'CAN1', 'CAN2', 'CRC', 'RTC', 'DAC'])

STM32_HAL = r'''/* Tracefold stand-in for the STM32 HAL (the project does not contain the vendor driver folder).
 * Types, constants and function declarations only. Every HAL function becomes a fake that a test controls,
 * and peripheral pointers (GPIOA, USART2, TIM3, ...) point at host memory at the real register addresses. */
#ifndef TF_STM32_HAL_STANDIN_H
#define TF_STM32_HAL_STANDIN_H
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include "cmsis_compiler.h"
#ifdef __cplusplus
extern "C" {
#endif
#ifndef __IO
#define __IO volatile
#endif
#ifndef __I
#define __I volatile const
#endif
#ifndef __O
#define __O volatile
#endif
#ifndef UNUSED
#define UNUSED(X) (void)(X)
#endif
#ifndef __weak
#define __weak __attribute__((weak))
#endif
#define HAL_MAX_DELAY 0xFFFFFFFFU
#define SET_BIT(REG, BIT) ((REG) |= (BIT))
#define CLEAR_BIT(REG, BIT) ((REG) &= ~(BIT))
#define READ_BIT(REG, BIT) ((REG) & (BIT))
#define WRITE_REG(REG, VAL) ((REG) = (VAL))
#define READ_REG(REG) ((REG))
#define MODIFY_REG(REG, CLEARMASK, SETMASK) WRITE_REG((REG), (((READ_REG(REG)) & (~(CLEARMASK))) | (SETMASK)))

typedef enum { HAL_OK = 0x00U, HAL_ERROR = 0x01U, HAL_BUSY = 0x02U, HAL_TIMEOUT = 0x03U } HAL_StatusTypeDef;
typedef enum { HAL_UNLOCKED = 0x00U, HAL_LOCKED = 0x01U } HAL_LockTypeDef;
typedef enum { RESET = 0U, SET = 1U } FlagStatus, ITStatus;
typedef enum { DISABLE = 0U, ENABLE = 1U } FunctionalState;
typedef enum { SUCCESS = 0U, ERROR = 1U } ErrorStatus;
typedef enum { NonMaskableInt_IRQn = -14, HardFault_IRQn = -13, SysTick_IRQn = -1, WWDG_IRQn = 0, EXTI0_IRQn = 6, EXTI1_IRQn = 7,
               EXTI2_IRQn = 8, EXTI3_IRQn = 9, EXTI4_IRQn = 10, ADC_IRQn = 18, EXTI9_5_IRQn = 23, TIM1_UP_TIM10_IRQn = 25,
               TIM2_IRQn = 28, TIM3_IRQn = 29, TIM4_IRQn = 30, I2C1_EV_IRQn = 31, I2C1_ER_IRQn = 32, SPI1_IRQn = 35, SPI2_IRQn = 36,
               USART1_IRQn = 37, USART2_IRQn = 38, USART3_IRQn = 39, EXTI15_10_IRQn = 40, TIM6_DAC_IRQn = 54, TIM7_IRQn = 55 } IRQn_Type;

/* ---- GPIO */
typedef enum { GPIO_PIN_RESET = 0U, GPIO_PIN_SET } GPIO_PinState;
typedef struct { __IO uint32_t MODER, OTYPER, OSPEEDR, PUPDR, IDR, ODR, BSRR, LCKR, AFR[2]; } GPIO_TypeDef;
typedef struct { uint32_t Pin, Mode, Pull, Speed, Alternate; } GPIO_InitTypeDef;
@PINS@
#define GPIO_PIN_All ((uint16_t)0xFFFFU)
#define GPIO_MODE_INPUT 0x00000000U
#define GPIO_MODE_OUTPUT_PP 0x00000001U
#define GPIO_MODE_OUTPUT_OD 0x00000011U
#define GPIO_MODE_AF_PP 0x00000002U
#define GPIO_MODE_AF_OD 0x00000012U
#define GPIO_MODE_ANALOG 0x00000003U
#define GPIO_MODE_IT_RISING 0x10110000U
#define GPIO_MODE_IT_FALLING 0x10210000U
#define GPIO_MODE_IT_RISING_FALLING 0x10310000U
#define GPIO_NOPULL 0x00000000U
#define GPIO_PULLUP 0x00000001U
#define GPIO_PULLDOWN 0x00000002U
#define GPIO_SPEED_FREQ_LOW 0x00000000U
#define GPIO_SPEED_FREQ_MEDIUM 0x00000001U
#define GPIO_SPEED_FREQ_HIGH 0x00000002U
#define GPIO_SPEED_FREQ_VERY_HIGH 0x00000003U
@PORTS@

/* ---- peripherals (register layout of the STM32F4 family) */
typedef struct { __IO uint32_t SR, DR, BRR, CR1, CR2, CR3, GTPR; } USART_TypeDef;
typedef struct { __IO uint32_t CR1, CR2, OAR1, OAR2, DR, SR1, SR2, CCR, TRISE, FLTR; } I2C_TypeDef;
typedef struct { __IO uint32_t CR1, CR2, SR, DR, CRCPR, RXCRCR, TXCRCR, I2SCFGR, I2SPR; } SPI_TypeDef;
typedef struct { __IO uint32_t SR, CR1, CR2, SMPR1, SMPR2, JOFR1, JOFR2, JOFR3, JOFR4, HTR, LTR, SQR1, SQR2, SQR3, JSQR, JDR1, JDR2, JDR3, JDR4, DR; } ADC_TypeDef;
typedef struct { __IO uint32_t CR1, CR2, SMCR, DIER, SR, EGR, CCMR1, CCMR2, CCER, CNT, PSC, ARR, RCR, CCR1, CCR2, CCR3, CCR4, BDTR, DCR, DMAR, OR; } TIM_TypeDef;
typedef struct { __IO uint32_t CR, NDTR, PAR, M0AR, M1AR, FCR; } DMA_Stream_TypeDef;
typedef struct { __IO uint32_t KR, PR, RLR, SR; } IWDG_TypeDef;
#define USART1 ((USART_TypeDef *)0x40011000UL)
#define USART2 ((USART_TypeDef *)0x40004400UL)
#define USART3 ((USART_TypeDef *)0x40004800UL)
#define UART4 ((USART_TypeDef *)0x40004C00UL)
#define UART5 ((USART_TypeDef *)0x40005000UL)
#define USART6 ((USART_TypeDef *)0x40011400UL)
#define I2C1 ((I2C_TypeDef *)0x40005400UL)
#define I2C2 ((I2C_TypeDef *)0x40005800UL)
#define I2C3 ((I2C_TypeDef *)0x40005C00UL)
#define SPI1 ((SPI_TypeDef *)0x40013000UL)
#define SPI2 ((SPI_TypeDef *)0x40003800UL)
#define SPI3 ((SPI_TypeDef *)0x40003C00UL)
#define ADC1 ((ADC_TypeDef *)0x40012000UL)
#define ADC2 ((ADC_TypeDef *)0x40012100UL)
#define ADC3 ((ADC_TypeDef *)0x40012200UL)
#define TIM1 ((TIM_TypeDef *)0x40010000UL)
#define TIM2 ((TIM_TypeDef *)0x40000000UL)
#define TIM3 ((TIM_TypeDef *)0x40000400UL)
#define TIM4 ((TIM_TypeDef *)0x40000800UL)
#define TIM5 ((TIM_TypeDef *)0x40000C00UL)
#define TIM6 ((TIM_TypeDef *)0x40001000UL)
#define TIM7 ((TIM_TypeDef *)0x40001400UL)
#define TIM8 ((TIM_TypeDef *)0x40010400UL)
#define IWDG ((IWDG_TypeDef *)0x40003000UL)
#define USART_SR_PE (1U << 0)
#define USART_SR_FE (1U << 1)
#define USART_SR_NE (1U << 2)
#define USART_SR_ORE (1U << 3)
#define USART_SR_IDLE (1U << 4)
#define USART_SR_RXNE (1U << 5)
#define USART_SR_TC (1U << 6)
#define USART_SR_TXE (1U << 7)
#define UART_FLAG_RXNE USART_SR_RXNE
#define UART_FLAG_TC USART_SR_TC
#define UART_FLAG_TXE USART_SR_TXE
#define UART_FLAG_IDLE USART_SR_IDLE
#define UART_FLAG_ORE USART_SR_ORE
#define TIM_SR_UIF (1U << 0)
#define TIM_FLAG_UPDATE TIM_SR_UIF
#define TIM_IT_UPDATE (1U << 0)
#define TIM_CHANNEL_1 0x00000000U
#define TIM_CHANNEL_2 0x00000004U
#define TIM_CHANNEL_3 0x00000008U
#define TIM_CHANNEL_4 0x0000000CU
#define TIM_CHANNEL_ALL 0x0000003CU
#define ADC_CHANNEL_0 0x00000000U
#define ADC_CHANNEL_1 0x00000001U
#define ADC_CHANNEL_2 0x00000002U
#define ADC_CHANNEL_3 0x00000003U
#define I2C_MEMADD_SIZE_8BIT 0x00000001U
#define I2C_MEMADD_SIZE_16BIT 0x00000010U

/* ---- handles (the fields firmware code reads most often) */
typedef enum { HAL_DMA_STATE_RESET = 0, HAL_DMA_STATE_READY, HAL_DMA_STATE_BUSY } HAL_DMA_StateTypeDef;
typedef struct __DMA_HandleTypeDef { DMA_Stream_TypeDef *Instance; struct { uint32_t Channel, Direction, PeriphInc, MemInc, PeriphDataAlignment, MemDataAlignment, Mode, Priority; } Init;
                                     HAL_LockTypeDef Lock; __IO HAL_DMA_StateTypeDef State; void *Parent; __IO uint32_t ErrorCode; } DMA_HandleTypeDef;
typedef struct { uint32_t BaudRate, WordLength, StopBits, Parity, Mode, HwFlowCtl, OverSampling; } UART_InitTypeDef;
typedef enum { HAL_UART_STATE_RESET = 0x00U, HAL_UART_STATE_READY = 0x20U, HAL_UART_STATE_BUSY = 0x24U, HAL_UART_STATE_BUSY_TX = 0x21U,
               HAL_UART_STATE_BUSY_RX = 0x22U, HAL_UART_STATE_ERROR = 0xE0U } HAL_UART_StateTypeDef;
typedef struct __UART_HandleTypeDef { USART_TypeDef *Instance; UART_InitTypeDef Init; const uint8_t *pTxBuffPtr; uint16_t TxXferSize; __IO uint16_t TxXferCount;
                                      uint8_t *pRxBuffPtr; uint16_t RxXferSize; __IO uint16_t RxXferCount; DMA_HandleTypeDef *hdmatx, *hdmarx;
                                      HAL_LockTypeDef Lock; __IO HAL_UART_StateTypeDef gState, RxState; __IO uint32_t ErrorCode; } UART_HandleTypeDef;
typedef struct { uint32_t ClockSpeed, DutyCycle, OwnAddress1, AddressingMode, DualAddressMode, OwnAddress2, GeneralCallMode, NoStretchMode; } I2C_InitTypeDef;
typedef enum { HAL_I2C_STATE_RESET = 0x00U, HAL_I2C_STATE_READY = 0x20U, HAL_I2C_STATE_BUSY = 0x24U } HAL_I2C_StateTypeDef;
typedef struct __I2C_HandleTypeDef { I2C_TypeDef *Instance; I2C_InitTypeDef Init; uint8_t *pBuffPtr; uint16_t XferSize; __IO uint16_t XferCount;
                                     DMA_HandleTypeDef *hdmatx, *hdmarx; HAL_LockTypeDef Lock; __IO HAL_I2C_StateTypeDef State; __IO uint32_t ErrorCode; } I2C_HandleTypeDef;
typedef struct { uint32_t Mode, Direction, DataSize, CLKPolarity, CLKPhase, NSS, BaudRatePrescaler, FirstBit, TIMode, CRCCalculation, CRCPolynomial; } SPI_InitTypeDef;
typedef enum { HAL_SPI_STATE_RESET = 0x00U, HAL_SPI_STATE_READY = 0x01U, HAL_SPI_STATE_BUSY = 0x02U } HAL_SPI_StateTypeDef;
typedef struct __SPI_HandleTypeDef { SPI_TypeDef *Instance; SPI_InitTypeDef Init; const uint8_t *pTxBuffPtr; uint16_t TxXferSize; __IO uint16_t TxXferCount;
                                     uint8_t *pRxBuffPtr; uint16_t RxXferSize; __IO uint16_t RxXferCount; DMA_HandleTypeDef *hdmatx, *hdmarx;
                                     HAL_LockTypeDef Lock; __IO HAL_SPI_StateTypeDef State; __IO uint32_t ErrorCode; } SPI_HandleTypeDef;
typedef struct { uint32_t ClockPrescaler, Resolution, DataAlign, ScanConvMode, EOCSelection, ContinuousConvMode, NbrOfConversion,
                 DiscontinuousConvMode, NbrOfDiscConversion, ExternalTrigConv, ExternalTrigConvEdge, DMAContinuousRequests; } ADC_InitTypeDef;
typedef struct { uint32_t Channel, Rank, SamplingTime, Offset; } ADC_ChannelConfTypeDef;
typedef struct __ADC_HandleTypeDef { ADC_TypeDef *Instance; ADC_InitTypeDef Init; __IO uint32_t NbrOfCurrentConversionRank; DMA_HandleTypeDef *DMA_Handle;
                                     HAL_LockTypeDef Lock; __IO uint32_t State; __IO uint32_t ErrorCode; } ADC_HandleTypeDef;
typedef struct { uint32_t Prescaler, CounterMode, Period, ClockDivision, RepetitionCounter, AutoReloadPreload; } TIM_Base_InitTypeDef;
typedef struct { uint32_t OCMode, Pulse, OCPolarity, OCNPolarity, OCFastMode, OCIdleState, OCNIdleState; } TIM_OC_InitTypeDef;
typedef enum { HAL_TIM_ACTIVE_CHANNEL_1 = 0x01U, HAL_TIM_ACTIVE_CHANNEL_2 = 0x02U, HAL_TIM_ACTIVE_CHANNEL_3 = 0x04U,
               HAL_TIM_ACTIVE_CHANNEL_4 = 0x08U, HAL_TIM_ACTIVE_CHANNEL_CLEARED = 0x00U } HAL_TIM_ActiveChannel;
typedef struct __TIM_HandleTypeDef { TIM_TypeDef *Instance; TIM_Base_InitTypeDef Init; HAL_TIM_ActiveChannel Channel; DMA_HandleTypeDef *hdma[7];
                                     HAL_LockTypeDef Lock; __IO uint32_t State; } TIM_HandleTypeDef;
typedef struct { IWDG_TypeDef *Instance; struct { uint32_t Prescaler, Reload; } Init; } IWDG_HandleTypeDef;

#define __HAL_TIM_SET_COMPARE(h, ch, v) (*(&((h)->Instance->CCR1) + ((ch) >> 2U)) = (v))
#define __HAL_TIM_GET_COMPARE(h, ch) (*(&((h)->Instance->CCR1) + ((ch) >> 2U)))
#define __HAL_TIM_SET_COUNTER(h, v) ((h)->Instance->CNT = (v))
#define __HAL_TIM_GET_COUNTER(h) ((h)->Instance->CNT)
#define __HAL_TIM_SET_AUTORELOAD(h, v) do { (h)->Instance->ARR = (v); (h)->Init.Period = (v); } while (0)
#define __HAL_TIM_GET_AUTORELOAD(h) ((h)->Instance->ARR)
#define __HAL_TIM_SET_PRESCALER(h, v) ((h)->Instance->PSC = (v))
#define __HAL_TIM_CLEAR_FLAG(h, f) ((h)->Instance->SR = ~(f))
#define __HAL_TIM_GET_FLAG(h, f) (((h)->Instance->SR & (f)) == (f))
#define __HAL_TIM_ENABLE(h) ((h)->Instance->CR1 |= 1U)
#define __HAL_TIM_DISABLE(h) ((h)->Instance->CR1 &= ~1U)
#define __HAL_UART_GET_FLAG(h, f) ((((h)->Instance->SR) & (f)) == (f))
#define __HAL_UART_CLEAR_FLAG(h, f) ((h)->Instance->SR = ~(f))
#define __HAL_UART_ENABLE_IT(h, it) ((void)(h), (void)(it))
#define __HAL_UART_DISABLE_IT(h, it) ((void)(h), (void)(it))
#define __HAL_UART_CLEAR_IDLEFLAG(h) ((void)(h))
#define __HAL_UART_CLEAR_OREFLAG(h) ((void)(h))
#define __HAL_GPIO_EXTI_CLEAR_IT(pin) ((void)(pin))
#define __HAL_GPIO_EXTI_GET_IT(pin) (0U)
#define __HAL_IWDG_RELOAD_COUNTER(h) ((h)->Instance->KR = 0xAAAAU)
#define __HAL_LINKDMA(h, field, dma) do { (h)->field = &(dma); (dma).Parent = (h); } while (0)
@CLOCKS@

/* ---- functions: each one is a fake in tests */
HAL_StatusTypeDef HAL_Init(void);
void HAL_Delay(uint32_t Delay);
uint32_t HAL_GetTick(void);
void HAL_IncTick(void);
void HAL_SuspendTick(void);
void HAL_ResumeTick(void);
void HAL_NVIC_SetPriority(IRQn_Type IRQn, uint32_t PreemptPriority, uint32_t SubPriority);
void HAL_NVIC_EnableIRQ(IRQn_Type IRQn);
void HAL_NVIC_DisableIRQ(IRQn_Type IRQn);
void HAL_NVIC_SystemReset(void);
void HAL_GPIO_Init(GPIO_TypeDef *GPIOx, GPIO_InitTypeDef *GPIO_Init);
void HAL_GPIO_DeInit(GPIO_TypeDef *GPIOx, uint32_t GPIO_Pin);
GPIO_PinState HAL_GPIO_ReadPin(GPIO_TypeDef *GPIOx, uint16_t GPIO_Pin);
void HAL_GPIO_WritePin(GPIO_TypeDef *GPIOx, uint16_t GPIO_Pin, GPIO_PinState PinState);
void HAL_GPIO_TogglePin(GPIO_TypeDef *GPIOx, uint16_t GPIO_Pin);
void HAL_GPIO_EXTI_IRQHandler(uint16_t GPIO_Pin);
void HAL_GPIO_EXTI_Callback(uint16_t GPIO_Pin);
HAL_StatusTypeDef HAL_UART_Init(UART_HandleTypeDef *huart);
HAL_StatusTypeDef HAL_UART_Transmit(UART_HandleTypeDef *huart, const uint8_t *pData, uint16_t Size, uint32_t Timeout);
HAL_StatusTypeDef HAL_UART_Receive(UART_HandleTypeDef *huart, uint8_t *pData, uint16_t Size, uint32_t Timeout);
HAL_StatusTypeDef HAL_UART_Transmit_IT(UART_HandleTypeDef *huart, const uint8_t *pData, uint16_t Size);
HAL_StatusTypeDef HAL_UART_Receive_IT(UART_HandleTypeDef *huart, uint8_t *pData, uint16_t Size);
HAL_StatusTypeDef HAL_UART_Transmit_DMA(UART_HandleTypeDef *huart, const uint8_t *pData, uint16_t Size);
HAL_StatusTypeDef HAL_UART_Receive_DMA(UART_HandleTypeDef *huart, uint8_t *pData, uint16_t Size);
HAL_StatusTypeDef HAL_UARTEx_ReceiveToIdle_DMA(UART_HandleTypeDef *huart, uint8_t *pData, uint16_t Size);
HAL_StatusTypeDef HAL_UART_AbortReceive(UART_HandleTypeDef *huart);
void HAL_UART_IRQHandler(UART_HandleTypeDef *huart);
void HAL_UART_TxCpltCallback(UART_HandleTypeDef *huart);
void HAL_UART_RxCpltCallback(UART_HandleTypeDef *huart);
void HAL_UART_ErrorCallback(UART_HandleTypeDef *huart);
void HAL_UARTEx_RxEventCallback(UART_HandleTypeDef *huart, uint16_t Size);
HAL_StatusTypeDef HAL_I2C_Init(I2C_HandleTypeDef *hi2c);
HAL_StatusTypeDef HAL_I2C_Master_Transmit(I2C_HandleTypeDef *hi2c, uint16_t DevAddress, uint8_t *pData, uint16_t Size, uint32_t Timeout);
HAL_StatusTypeDef HAL_I2C_Master_Receive(I2C_HandleTypeDef *hi2c, uint16_t DevAddress, uint8_t *pData, uint16_t Size, uint32_t Timeout);
HAL_StatusTypeDef HAL_I2C_Master_Transmit_IT(I2C_HandleTypeDef *hi2c, uint16_t DevAddress, uint8_t *pData, uint16_t Size);
HAL_StatusTypeDef HAL_I2C_Master_Transmit_DMA(I2C_HandleTypeDef *hi2c, uint16_t DevAddress, uint8_t *pData, uint16_t Size);
HAL_StatusTypeDef HAL_I2C_Mem_Write(I2C_HandleTypeDef *hi2c, uint16_t DevAddress, uint16_t MemAddress, uint16_t MemAddSize, uint8_t *pData, uint16_t Size, uint32_t Timeout);
HAL_StatusTypeDef HAL_I2C_Mem_Read(I2C_HandleTypeDef *hi2c, uint16_t DevAddress, uint16_t MemAddress, uint16_t MemAddSize, uint8_t *pData, uint16_t Size, uint32_t Timeout);
HAL_StatusTypeDef HAL_I2C_Mem_Write_DMA(I2C_HandleTypeDef *hi2c, uint16_t DevAddress, uint16_t MemAddress, uint16_t MemAddSize, uint8_t *pData, uint16_t Size);
HAL_StatusTypeDef HAL_I2C_Mem_Read_DMA(I2C_HandleTypeDef *hi2c, uint16_t DevAddress, uint16_t MemAddress, uint16_t MemAddSize, uint8_t *pData, uint16_t Size);
HAL_StatusTypeDef HAL_I2C_IsDeviceReady(I2C_HandleTypeDef *hi2c, uint16_t DevAddress, uint32_t Trials, uint32_t Timeout);
HAL_StatusTypeDef HAL_SPI_Init(SPI_HandleTypeDef *hspi);
HAL_StatusTypeDef HAL_SPI_Transmit(SPI_HandleTypeDef *hspi, const uint8_t *pData, uint16_t Size, uint32_t Timeout);
HAL_StatusTypeDef HAL_SPI_Receive(SPI_HandleTypeDef *hspi, uint8_t *pData, uint16_t Size, uint32_t Timeout);
HAL_StatusTypeDef HAL_SPI_TransmitReceive(SPI_HandleTypeDef *hspi, const uint8_t *pTxData, uint8_t *pRxData, uint16_t Size, uint32_t Timeout);
HAL_StatusTypeDef HAL_SPI_Transmit_DMA(SPI_HandleTypeDef *hspi, const uint8_t *pData, uint16_t Size);
HAL_StatusTypeDef HAL_SPI_Transmit_IT(SPI_HandleTypeDef *hspi, const uint8_t *pData, uint16_t Size);
HAL_StatusTypeDef HAL_SPI_Receive_DMA(SPI_HandleTypeDef *hspi, uint8_t *pData, uint16_t Size);
HAL_StatusTypeDef HAL_ADC_Init(ADC_HandleTypeDef *hadc);
HAL_StatusTypeDef HAL_ADC_ConfigChannel(ADC_HandleTypeDef *hadc, ADC_ChannelConfTypeDef *sConfig);
HAL_StatusTypeDef HAL_ADC_Start(ADC_HandleTypeDef *hadc);
HAL_StatusTypeDef HAL_ADC_Stop(ADC_HandleTypeDef *hadc);
HAL_StatusTypeDef HAL_ADC_PollForConversion(ADC_HandleTypeDef *hadc, uint32_t Timeout);
uint32_t HAL_ADC_GetValue(ADC_HandleTypeDef *hadc);
HAL_StatusTypeDef HAL_ADC_Start_IT(ADC_HandleTypeDef *hadc);
HAL_StatusTypeDef HAL_ADC_Start_DMA(ADC_HandleTypeDef *hadc, uint32_t *pData, uint32_t Length);
HAL_StatusTypeDef HAL_ADC_Stop_DMA(ADC_HandleTypeDef *hadc);
void HAL_ADC_ConvCpltCallback(ADC_HandleTypeDef *hadc);
HAL_StatusTypeDef HAL_TIM_Base_Init(TIM_HandleTypeDef *htim);
HAL_StatusTypeDef HAL_TIM_Base_Start(TIM_HandleTypeDef *htim);
HAL_StatusTypeDef HAL_TIM_Base_Stop(TIM_HandleTypeDef *htim);
HAL_StatusTypeDef HAL_TIM_Base_Start_IT(TIM_HandleTypeDef *htim);
HAL_StatusTypeDef HAL_TIM_Base_Stop_IT(TIM_HandleTypeDef *htim);
HAL_StatusTypeDef HAL_TIM_PWM_Init(TIM_HandleTypeDef *htim);
HAL_StatusTypeDef HAL_TIM_PWM_ConfigChannel(TIM_HandleTypeDef *htim, TIM_OC_InitTypeDef *sConfig, uint32_t Channel);
HAL_StatusTypeDef HAL_TIM_PWM_Start(TIM_HandleTypeDef *htim, uint32_t Channel);
HAL_StatusTypeDef HAL_TIM_PWM_Stop(TIM_HandleTypeDef *htim, uint32_t Channel);
HAL_StatusTypeDef HAL_TIM_OC_Start(TIM_HandleTypeDef *htim, uint32_t Channel);
HAL_StatusTypeDef HAL_TIM_IC_Start_IT(TIM_HandleTypeDef *htim, uint32_t Channel);
uint32_t HAL_TIM_ReadCapturedValue(TIM_HandleTypeDef *htim, uint32_t Channel);
HAL_StatusTypeDef HAL_TIM_Encoder_Start(TIM_HandleTypeDef *htim, uint32_t Channel);
void HAL_TIM_IRQHandler(TIM_HandleTypeDef *htim);
void HAL_TIM_PeriodElapsedCallback(TIM_HandleTypeDef *htim);
void HAL_TIM_IC_CaptureCallback(TIM_HandleTypeDef *htim);
HAL_StatusTypeDef HAL_IWDG_Init(IWDG_HandleTypeDef *hiwdg);
HAL_StatusTypeDef HAL_IWDG_Refresh(IWDG_HandleTypeDef *hiwdg);
void NVIC_EnableIRQ(IRQn_Type IRQn);
void NVIC_DisableIRQ(IRQn_Type IRQn);
void NVIC_SetPriority(IRQn_Type IRQn, uint32_t priority);
void NVIC_SystemReset(void);
void Error_Handler(void);
extern uint32_t SystemCoreClock;
#ifdef __cplusplus
}
#endif
#endif
'''.replace('@PINS@', _PINS).replace('@PORTS@', _PORTS).replace('@CLOCKS@', _CLOCKS)

INCLUDE_MAIN = '/* Tracefold stand-in: {name} is part of the STM32 HAL, which this project does not contain. */\n#pragma once\n#include "tf_stm32_hal.h"\n'


def standin(header, family):
    """Built-in content for a missing header, or None when there is no built-in stand-in for it."""
    name = header.rsplit('/', 1)[-1]
    if name == '_ansi.h':
        return NEWLIB_ANSI
    if family == 'cortex-m' and re.fullmatch(r'stm32[a-z]\d[a-z0-9]*xx(?:_hal(?:_\w+)?|_ll_\w+)?\.h|stm32[a-z]\d\w*xx\.h', name, re.I):
        return INCLUDE_MAIN.format(name=name)
    return None


def chip_guard_choice(lines, error_line, defines):
    """A header that stops with #error unless one chip family symbol is defined (for example STM32F4): read the
    #if/#elif chain above the #error and pick a symbol. Prefers one matching a known device define, then STM32F4."""
    symbols = []
    for number in range(min(error_line, len(lines)) - 1, -1, -1):
        text = lines[number].strip()
        if not text.startswith('#'):
            continue
        directive = re.match(r'#\s*(\w+)', text)
        kind = directive.group(1) if directive else ''
        if kind in ('elif', 'if', 'ifdef', 'ifndef'):
            symbols = re.findall(r'defined\s*\(?\s*([A-Za-z_]\w*)', text) + (re.findall(r'#\s*ifdef\s+([A-Za-z_]\w*)', text)) + symbols
            if kind != 'elif':
                break
        elif kind in ('endif',):
            break
    symbols = list(dict.fromkeys(s for s in symbols if not s.startswith('__')))
    if not symbols:
        return None
    known = ' '.join(defines).upper()
    for symbol in symbols:
        if symbol.upper() in known or any(d.upper().startswith(symbol.upper()) for d in defines):
            return symbol
    for preferred in ('STM32F4', 'STM32F1', 'ARDUINO_ARCH_AVR', 'ESP32'):
        if preferred in symbols:
            return preferred
    return symbols[0]
