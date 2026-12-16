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
#if defined(PERIPH_BASE) && !defined(TF_STM32_PROJECT_DEVICE)
/* The project's own device header came first: its registers, IRQ numbers and CMSIS-Core are used, and this file
   only adds the HAL layer the project does not contain. */
#define TF_STM32_PROJECT_DEVICE 1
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
#ifndef TF_STM32_PROJECT_DEVICE /* basic enums and IRQ numbers come from the device header */
typedef enum { RESET = 0U, SET = 1U } FlagStatus, ITStatus;
typedef enum { DISABLE = 0U, ENABLE = 1U } FunctionalState;
typedef enum { SUCCESS = 0U, ERROR = 1U } ErrorStatus;
typedef enum { NonMaskableInt_IRQn = -14, HardFault_IRQn = -13, SysTick_IRQn = -1, WWDG_IRQn = 0, EXTI0_IRQn = 6, EXTI1_IRQn = 7,
               EXTI2_IRQn = 8, EXTI3_IRQn = 9, EXTI4_IRQn = 10, ADC_IRQn = 18, EXTI9_5_IRQn = 23, TIM1_UP_TIM10_IRQn = 25,
               TIM2_IRQn = 28, TIM3_IRQn = 29, TIM4_IRQn = 30, I2C1_EV_IRQn = 31, I2C1_ER_IRQn = 32, SPI1_IRQn = 35, SPI2_IRQn = 36,
               USART1_IRQn = 37, USART2_IRQn = 38, USART3_IRQn = 39, EXTI15_10_IRQn = 40, TIM6_DAC_IRQn = 54, TIM7_IRQn = 55 } IRQn_Type;
#endif

/* ---- GPIO */
typedef enum { GPIO_PIN_RESET = 0U, GPIO_PIN_SET } GPIO_PinState;
#ifndef TF_STM32_PROJECT_DEVICE /* GPIO registers */
/* STM32F4 layout first; registers other families add (BRR, ASCR, HSLVR, SECCFGR, F1's CRL/CRH) follow, so code for any family builds. */
typedef struct { __IO uint32_t MODER, OTYPER, OSPEEDR, PUPDR, IDR, ODR, BSRR, LCKR, AFR[2], BRR, ASCR, HSLVR, SECCFGR, CRL, CRH; } GPIO_TypeDef;
#endif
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
#ifndef TF_STM32_PROJECT_DEVICE /* GPIO ports */
@PORTS@
#endif

#ifndef TF_STM32_PROJECT_DEVICE /* peripheral registers */
/* ---- peripherals: the STM32F4 layout first, then the registers newer families add (G0/G4/L4/H7/U5), so code for any family builds */
typedef struct { __IO uint32_t SR, DR, BRR, CR1, CR2, CR3, GTPR, RTOR, RQR, ISR, ICR, RDR, TDR, PRESC, AUTOCR; } USART_TypeDef;
typedef struct { __IO uint32_t CR1, CR2, OAR1, OAR2, DR, SR1, SR2, CCR, TRISE, FLTR, TIMINGR, TIMEOUTR, ISR, ICR, PECR, RXDR, TXDR; } I2C_TypeDef;
typedef struct { __IO uint32_t CR1, CR2, SR, DR, CRCPR, RXCRCR, TXCRCR, I2SCFGR, I2SPR, CFG1, CFG2, IER, IFCR, TXDR, RXDR, UDRDR; } SPI_TypeDef;
typedef struct { __IO uint32_t SR, CR1, CR2, SMPR1, SMPR2, JOFR1, JOFR2, JOFR3, JOFR4, HTR, LTR, SQR1, SQR2, SQR3, JSQR, JDR1, JDR2, JDR3, JDR4, DR,
                          ISR, IER, CR, CFGR, CFGR2, SQR4, TR1, TR2, TR3, DIFSEL, CALFACT; } ADC_TypeDef;
typedef struct { __IO uint32_t CR1, CR2, SMCR, DIER, SR, EGR, CCMR1, CCMR2, CCER, CNT, PSC, ARR, RCR, CCR1, CCR2, CCR3, CCR4, BDTR, DCR, DMAR, OR,
                          CCMR3, CCR5, CCR6, AF1, AF2, TISEL; } TIM_TypeDef;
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
#endif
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
#if defined(TF_STM32_PROJECT_DEVICE) && !defined(DMA1_Stream0)
#if defined(DMA1_Channel1)
typedef DMA_Channel_TypeDef tf_dma_instance_t;  /* families with DMA channels (G0, G4, L4, U5...) */
#else
typedef void tf_dma_instance_t;
#endif
#else
typedef DMA_Stream_TypeDef tf_dma_instance_t;   /* families with DMA streams (F2, F4, F7, H7) */
#endif
typedef enum { HAL_DMA_STATE_RESET = 0, HAL_DMA_STATE_READY, HAL_DMA_STATE_BUSY } HAL_DMA_StateTypeDef;
typedef struct __DMA_HandleTypeDef { tf_dma_instance_t *Instance; struct { uint32_t Channel, Direction, PeriphInc, MemInc, PeriphDataAlignment, MemDataAlignment, Mode, Priority; } Init;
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
#ifndef TF_STM32_PROJECT_DEVICE /* CMSIS-Core NVIC functions */
void NVIC_EnableIRQ(IRQn_Type IRQn);
void NVIC_DisableIRQ(IRQn_Type IRQn);
void NVIC_SetPriority(IRQn_Type IRQn, uint32_t priority);
void NVIC_SystemReset(void);
#endif
void Error_Handler(void);
extern uint32_t SystemCoreClock;
#ifdef __cplusplus
}
#endif
#endif
'''.replace('@PINS@', _PINS).replace('@PORTS@', _PORTS).replace('@CLOCKS@', _CLOCKS)

INCLUDE_MAIN = ('/* Tracefold stand-in: {name} is part of the STM32 HAL, which this project does not contain. */\n#pragma once\n'
                '{device}#include "tf_stm32_hal.h"\n')
# Like the real HAL, include the family's device header first when the project has it (stm32g4xx.h for stm32g4xx_hal_conf.h).
DEVICE_FIRST = '#if __has_include("{device}")\n#include "{device}"\n#endif\n'


CMSIS_CORE = r'''/* Tracefold stand-in for the CMSIS-Core header @NAME@ (missing from the project): the Cortex-M system
   registers (NVIC, SCB, SysTick, CoreDebug, DWT) at their real addresses, which the test program provides as memory. */
#ifndef TF_CMSIS_CORE_H
#define TF_CMSIS_CORE_H
#include <stdint.h>
#include "cmsis_compiler.h"
#ifdef __cplusplus
extern "C" {
#endif
#ifdef __cplusplus
#define __I volatile
#else
#define __I volatile const
#endif
#define __O volatile
#define __IO volatile
#define __IM volatile const
#define __OM volatile
#define __IOM volatile
#ifndef __NVIC_PRIO_BITS
#define __NVIC_PRIO_BITS 4U
#endif
#ifndef __CM_CMSIS_VERSION
#define __CM_CMSIS_VERSION 0x00050006U
#endif
typedef struct {
  __IOM uint32_t ISER[8U]; uint32_t RESERVED0[24U]; __IOM uint32_t ICER[8U]; uint32_t RESERVED1[24U];
  __IOM uint32_t ISPR[8U]; uint32_t RESERVED2[24U]; __IOM uint32_t ICPR[8U]; uint32_t RESERVED3[24U];
  __IOM uint32_t IABR[8U]; uint32_t RESERVED4[56U]; __IOM uint8_t IP[240U]; uint32_t RESERVED5[644U]; __OM uint32_t STIR;
} NVIC_Type;
typedef struct {
  __IM uint32_t CPUID; __IOM uint32_t ICSR; __IOM uint32_t VTOR; __IOM uint32_t AIRCR; __IOM uint32_t SCR; __IOM uint32_t CCR;
  __IOM uint8_t SHP[12U]; __IOM uint32_t SHCSR; __IOM uint32_t CFSR; __IOM uint32_t HFSR; __IOM uint32_t DFSR;
  __IOM uint32_t MMFAR; __IOM uint32_t BFAR; __IOM uint32_t AFSR; __IM uint32_t PFR[2U]; __IM uint32_t DFR; __IM uint32_t ADR;
  __IM uint32_t MMFR[4U]; __IM uint32_t ISAR[5U]; uint32_t RESERVED0[5U]; __IOM uint32_t CPACR;
} SCB_Type;
typedef struct { __IOM uint32_t CTRL; __IOM uint32_t LOAD; __IOM uint32_t VAL; __IM uint32_t CALIB; } SysTick_Type;
typedef struct { __IOM uint32_t DHCSR; __OM uint32_t DCRSR; __IOM uint32_t DCRDR; __IOM uint32_t DEMCR; } CoreDebug_Type;
typedef struct {
  __IOM uint32_t CTRL; __IOM uint32_t CYCCNT; __IOM uint32_t CPICNT; __IOM uint32_t EXCCNT; __IOM uint32_t SLEEPCNT;
  __IOM uint32_t LSUCNT; __IOM uint32_t FOLDCNT; __IM uint32_t PCSR;
} DWT_Type;
#define SCS_BASE (0xE000E000UL)
#define DWT_BASE (0xE0001000UL)
#define CoreDebug_BASE (0xE000EDF0UL)
#define SysTick_BASE (SCS_BASE + 0x0010UL)
#define NVIC_BASE (SCS_BASE + 0x0100UL)
#define SCB_BASE (SCS_BASE + 0x0D00UL)
#define SCB ((SCB_Type *)SCB_BASE)
#define SysTick ((SysTick_Type *)SysTick_BASE)
#define NVIC ((NVIC_Type *)NVIC_BASE)
#define CoreDebug ((CoreDebug_Type *)CoreDebug_BASE)
#define DWT ((DWT_Type *)DWT_BASE)
#define SCB_ICSR_PENDSVSET_Msk (1UL << 28U)
#define SCB_ICSR_PENDSVCLR_Msk (1UL << 27U)
#define SCB_ICSR_PENDSTSET_Msk (1UL << 26U)
#define SCB_ICSR_VECTACTIVE_Pos 0U
#define SCB_ICSR_VECTACTIVE_Msk (0x1FFUL)
#define SCB_AIRCR_VECTKEY_Pos 16U
#define SCB_AIRCR_VECTKEY_Msk (0xFFFFUL << SCB_AIRCR_VECTKEY_Pos)
#define SCB_AIRCR_PRIGROUP_Pos 8U
#define SCB_AIRCR_PRIGROUP_Msk (7UL << SCB_AIRCR_PRIGROUP_Pos)
#define SCB_AIRCR_SYSRESETREQ_Msk (1UL << 2U)
#define SCB_SCR_SLEEPDEEP_Msk (1UL << 2U)
#define SCB_SCR_SLEEPONEXIT_Msk (1UL << 1U)
#define SCB_SHCSR_USGFAULTENA_Msk (1UL << 18U)
#define SCB_SHCSR_BUSFAULTENA_Msk (1UL << 17U)
#define SCB_SHCSR_MEMFAULTENA_Msk (1UL << 16U)
#define SysTick_CTRL_COUNTFLAG_Msk (1UL << 16U)
#define SysTick_CTRL_CLKSOURCE_Msk (1UL << 2U)
#define SysTick_CTRL_TICKINT_Msk (1UL << 1U)
#define SysTick_CTRL_ENABLE_Msk (1UL)
#define SysTick_LOAD_RELOAD_Msk (0xFFFFFFUL)
#define SysTick_VAL_CURRENT_Msk (0xFFFFFFUL)
#define CoreDebug_DHCSR_C_DEBUGEN_Msk (1UL)
#define CoreDebug_DEMCR_TRCENA_Msk (1UL << 24U)
#define DWT_CTRL_CYCCNTENA_Msk (1UL)
static inline void __NVIC_EnableIRQ(int irq) { if (irq >= 0) NVIC->ISER[((uint32_t)irq) >> 5U] = 1UL << (((uint32_t)irq) & 0x1FUL); }
static inline void __NVIC_DisableIRQ(int irq) { if (irq >= 0) NVIC->ICER[((uint32_t)irq) >> 5U] = 1UL << (((uint32_t)irq) & 0x1FUL); }
static inline uint32_t __NVIC_GetEnableIRQ(int irq) { return irq >= 0 ? ((NVIC->ISER[((uint32_t)irq) >> 5U] >> (((uint32_t)irq) & 0x1FUL)) & 1UL) : 0U; }
static inline void __NVIC_SetPendingIRQ(int irq) { if (irq >= 0) NVIC->ISPR[((uint32_t)irq) >> 5U] = 1UL << (((uint32_t)irq) & 0x1FUL); }
static inline void __NVIC_ClearPendingIRQ(int irq) { if (irq >= 0) NVIC->ICPR[((uint32_t)irq) >> 5U] = 1UL << (((uint32_t)irq) & 0x1FUL); }
static inline uint32_t __NVIC_GetPendingIRQ(int irq) { return irq >= 0 ? ((NVIC->ISPR[((uint32_t)irq) >> 5U] >> (((uint32_t)irq) & 0x1FUL)) & 1UL) : 0U; }
static inline void __NVIC_SetPriority(int irq, uint32_t priority) {
  uint8_t value = (uint8_t)((priority << (8U - __NVIC_PRIO_BITS)) & 0xFFUL);
  if (irq >= 0) NVIC->IP[(uint32_t)irq] = value; else SCB->SHP[(((uint32_t)irq) & 0xFUL) - 4UL] = value;
}
static inline uint32_t __NVIC_GetPriority(int irq) {
  return (irq >= 0 ? NVIC->IP[(uint32_t)irq] : SCB->SHP[(((uint32_t)irq) & 0xFUL) - 4UL]) >> (8U - __NVIC_PRIO_BITS);
}
static inline void __NVIC_SetPriorityGrouping(uint32_t group) {
  SCB->AIRCR = (SCB->AIRCR & ~(SCB_AIRCR_VECTKEY_Msk | SCB_AIRCR_PRIGROUP_Msk)) | (0x5FAUL << SCB_AIRCR_VECTKEY_Pos) | ((group & 7UL) << SCB_AIRCR_PRIGROUP_Pos);
}
static inline uint32_t __NVIC_GetPriorityGrouping(void) { return (SCB->AIRCR & SCB_AIRCR_PRIGROUP_Msk) >> SCB_AIRCR_PRIGROUP_Pos; }
static inline uint32_t NVIC_EncodePriority(uint32_t group, uint32_t preempt, uint32_t sub) {
  uint32_t g = group & 7UL;
  uint32_t preempt_bits = ((7UL - g) > __NVIC_PRIO_BITS) ? __NVIC_PRIO_BITS : (7UL - g);
  uint32_t sub_bits = ((g + __NVIC_PRIO_BITS) < 7UL) ? 0UL : ((g - 7UL) + __NVIC_PRIO_BITS);
  return ((preempt & ((1UL << preempt_bits) - 1UL)) << sub_bits) | (sub & ((1UL << sub_bits) - 1UL));
}
/* On the chip this resets and never returns; here the request is recorded in SCB->AIRCR and the call returns. */
static inline void __NVIC_SystemReset(void) { SCB->AIRCR = (0x5FAUL << SCB_AIRCR_VECTKEY_Pos) | SCB_AIRCR_SYSRESETREQ_Msk; }
#define NVIC_EnableIRQ(irq) __NVIC_EnableIRQ((int)(irq))
#define NVIC_DisableIRQ(irq) __NVIC_DisableIRQ((int)(irq))
#define NVIC_GetEnableIRQ(irq) __NVIC_GetEnableIRQ((int)(irq))
#define NVIC_SetPendingIRQ(irq) __NVIC_SetPendingIRQ((int)(irq))
#define NVIC_ClearPendingIRQ(irq) __NVIC_ClearPendingIRQ((int)(irq))
#define NVIC_GetPendingIRQ(irq) __NVIC_GetPendingIRQ((int)(irq))
#define NVIC_SetPriority(irq, priority) __NVIC_SetPriority((int)(irq), (priority))
#define NVIC_GetPriority(irq) __NVIC_GetPriority((int)(irq))
#define NVIC_SetPriorityGrouping __NVIC_SetPriorityGrouping
#define NVIC_GetPriorityGrouping __NVIC_GetPriorityGrouping
#define NVIC_SystemReset __NVIC_SystemReset
static inline uint32_t SysTick_Config(uint32_t ticks) {
  if ((ticks - 1UL) > SysTick_LOAD_RELOAD_Msk) return 1UL;
  SysTick->LOAD = ticks - 1UL;
  SCB->SHP[11] = (uint8_t)(((1UL << __NVIC_PRIO_BITS) - 1UL) << (8U - __NVIC_PRIO_BITS));
  SysTick->VAL = 0UL;
  SysTick->CTRL = SysTick_CTRL_CLKSOURCE_Msk | SysTick_CTRL_TICKINT_Msk | SysTick_CTRL_ENABLE_Msk;
  return 0UL;
}
#ifdef __cplusplus
}
#endif
#endif
'''


FREERTOS_HOST_PORT = r"""/* Tracefold host port of FreeRTOS (portmacro.h). The project keeps its own FreeRTOS headers; only the port, which is
   assembly for the real CPU, is replaced. Critical sections and yields become calls the tests can count. */
#ifndef PORTMACRO_H
#define PORTMACRO_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
#define portCHAR char
#define portFLOAT float
#define portDOUBLE double
#define portLONG long
#define portSHORT short
#define portSTACK_TYPE uint32_t
#define portBASE_TYPE long
typedef portSTACK_TYPE StackType_t;
typedef long BaseType_t;
typedef unsigned long UBaseType_t;
#if (defined(configUSE_16_BIT_TICKS) && configUSE_16_BIT_TICKS == 1) || \
    (defined(configTICK_TYPE_WIDTH_IN_BITS) && defined(TICK_TYPE_WIDTH_16_BITS) && configTICK_TYPE_WIDTH_IN_BITS == TICK_TYPE_WIDTH_16_BITS)
typedef uint16_t TickType_t;
#define portMAX_DELAY (TickType_t)0xffff
#else
typedef uint32_t TickType_t;
#define portMAX_DELAY (TickType_t)0xffffffffUL
#define portTICK_TYPE_IS_ATOMIC 1
#endif
#define portSTACK_GROWTH (-1)
#define portTICK_PERIOD_MS ((TickType_t)1000 / configTICK_RATE_HZ)
#define portBYTE_ALIGNMENT 8
#define portNOP()
#define portINLINE inline
#define portFORCE_INLINE inline
#define portDONT_DISCARD __attribute__((used))
#define portMEMORY_BARRIER()
#define portASSERT_IF_INTERRUPT_PRIORITY_INVALID()
void vPortYield(void);
void vPortEnterCritical(void);
void vPortExitCritical(void);
uint32_t ulPortSetInterruptMask(void);
void vPortClearInterruptMask(uint32_t mask);
#define portYIELD() vPortYield()
#define portYIELD_WITHIN_API portYIELD
#define portEND_SWITCHING_ISR(switch_required) do { if (switch_required) portYIELD(); } while (0)
#define portYIELD_FROM_ISR(switch_required) portEND_SWITCHING_ISR(switch_required)
#define portDISABLE_INTERRUPTS() ((void)ulPortSetInterruptMask())
#define portENABLE_INTERRUPTS() vPortClearInterruptMask(0)
#define portSET_INTERRUPT_MASK_FROM_ISR() ulPortSetInterruptMask()
#define portCLEAR_INTERRUPT_MASK_FROM_ISR(mask) vPortClearInterruptMask(mask)
#define portENTER_CRITICAL() vPortEnterCritical()
#define portEXIT_CRITICAL() vPortExitCritical()
#define portTASK_FUNCTION_PROTO(function, parameters) void function(void *parameters)
#define portTASK_FUNCTION(function, parameters) void function(void *parameters)
#ifdef __cplusplus
}
#endif
#endif
"""

def standin(header, family):
    """Built-in content for a missing header, or None when there is no built-in stand-in for it."""
    name = header.rsplit('/', 1)[-1]
    if name == '_ansi.h':
        return NEWLIB_ANSI
    if family == 'cortex-m' and re.fullmatch(r'core_(?:cm\d+\w*|sc\d+|armv8m\w+|starmc\d+)\.h', name, re.I):
        return CMSIS_CORE.replace('@NAME@', name)
    if family == 'cortex-m' and re.fullmatch(r'stm32[a-z]\d[a-z0-9]*xx(?:_hal(?:_\w+)?|_ll_\w+)?\.h|stm32[a-z]\d\w*xx\.h', name, re.I):
        series = re.match(r'(stm32[a-z]\d)', name, re.I).group(1).lower() + 'xx.h'
        return INCLUDE_MAIN.format(name=name, device='' if name.lower() == series else DEVICE_FIRST.format(device=series))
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


# ---------------------------------------------------------------- RTOS and ESP-IDF
# Used only when the project does not contain these headers. Every call is a plain function, so it becomes a fake the
# tests control (for example what xQueueReceive returns); nothing is scheduled and no task really runs.

FREERTOS = r'''/* Tracefold stand-in for FreeRTOS (the kernel is not part of this project). Declarations only. */
#ifndef TF_FREERTOS_H
#define TF_FREERTOS_H
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef long BaseType_t;
typedef unsigned long UBaseType_t;
typedef uint32_t TickType_t;
typedef uint32_t StackType_t;
typedef void *TaskHandle_t;
typedef void *QueueHandle_t;
typedef void *SemaphoreHandle_t;
typedef void *TimerHandle_t;
typedef void *EventGroupHandle_t;
typedef void *StreamBufferHandle_t;
typedef void *MessageBufferHandle_t;
typedef uint32_t EventBits_t;
typedef void (*TaskFunction_t)(void *);
typedef void (*TimerCallbackFunction_t)(TimerHandle_t);
typedef struct { volatile uint32_t owner; volatile uint32_t count; } portMUX_TYPE;
typedef struct { uint8_t tf_storage[96]; } StaticTask_t, StaticQueue_t, StaticSemaphore_t, StaticTimer_t, StaticEventGroup_t;
/* Names from older FreeRTOS versions that projects still use. */
typedef TaskHandle_t xTaskHandle;
typedef QueueHandle_t xQueueHandle;
typedef SemaphoreHandle_t xSemaphoreHandle;
typedef TimerHandle_t xTimerHandle;
typedef TickType_t portTickType;
typedef BaseType_t portBASE_TYPE;
typedef enum { eRunning = 0, eReady, eBlocked, eSuspended, eDeleted, eInvalid } eTaskState;
typedef enum { eNoAction = 0, eSetBits, eIncrement, eSetValueWithOverwrite, eSetValueWithoutOverwrite } eNotifyAction;
#define pdFALSE ((BaseType_t)0)
#define pdTRUE ((BaseType_t)1)
#define pdPASS pdTRUE
#define pdFAIL pdFALSE
#define errQUEUE_EMPTY ((BaseType_t)0)
#define errQUEUE_FULL ((BaseType_t)0)
#define portMAX_DELAY ((TickType_t)0xffffffffUL)
#ifndef configTICK_RATE_HZ
#define configTICK_RATE_HZ 1000
#endif
#ifndef configMINIMAL_STACK_SIZE
#define configMINIMAL_STACK_SIZE 128
#endif
#ifndef configMAX_PRIORITIES
#define configMAX_PRIORITIES 25
#endif
#ifndef configTIMER_TASK_PRIORITY
#define configTIMER_TASK_PRIORITY 1
#endif
#ifndef configASSERT
#define configASSERT(x) ((void)(x))
#endif
#define tskIDLE_PRIORITY ((UBaseType_t)0)
#define tskNO_AFFINITY 0x7fffffff
#define portTICK_PERIOD_MS ((TickType_t)1000 / configTICK_RATE_HZ)
#define portTICK_RATE_MS portTICK_PERIOD_MS
#define pdMS_TO_TICKS(ms) ((TickType_t)(((TickType_t)(ms) * (TickType_t)configTICK_RATE_HZ) / (TickType_t)1000U))
#define pdTICKS_TO_MS(t) ((TickType_t)(((TickType_t)(t) * (TickType_t)1000U) / (TickType_t)configTICK_RATE_HZ))
#define portMUX_INITIALIZER_UNLOCKED {0, 0}
#define portYIELD() vPortYield()
#define portYIELD_FROM_ISR(...) vPortYield()
#define portEND_SWITCHING_ISR(x) ((void)(x))
#define taskYIELD() vPortYield()
#define taskENTER_CRITICAL(...) vPortEnterCritical()
#define taskEXIT_CRITICAL(...) vPortExitCritical()
#define taskENTER_CRITICAL_ISR(...) vPortEnterCritical()
#define taskEXIT_CRITICAL_ISR(...) vPortExitCritical()
#define portENTER_CRITICAL(...) vPortEnterCritical()
#define portEXIT_CRITICAL(...) vPortExitCritical()
#define portENTER_CRITICAL_ISR(...) vPortEnterCritical()
#define portEXIT_CRITICAL_ISR(...) vPortExitCritical()
#define taskDISABLE_INTERRUPTS() vPortEnterCritical()
#define taskENABLE_INTERRUPTS() vPortExitCritical()
#define portDISABLE_INTERRUPTS() vPortEnterCritical()
#define portENABLE_INTERRUPTS() vPortExitCritical()
#define taskSCHEDULER_RUNNING 2
void vPortYield(void);
void vPortEnterCritical(void);
void vPortExitCritical(void);
BaseType_t xTaskCreate(TaskFunction_t code, const char *name, uint32_t stack, void *parameters, UBaseType_t priority, TaskHandle_t *created);
BaseType_t xTaskCreatePinnedToCore(TaskFunction_t code, const char *name, uint32_t stack, void *parameters, UBaseType_t priority, TaskHandle_t *created, BaseType_t core);
TaskHandle_t xTaskCreateStatic(TaskFunction_t code, const char *name, uint32_t stack, void *parameters, UBaseType_t priority, StackType_t *stack_buffer, StaticTask_t *task_buffer);
void vTaskDelete(TaskHandle_t task);
void vTaskDelay(TickType_t ticks);
void vTaskDelayUntil(TickType_t *previous_wake, TickType_t increment);
BaseType_t xTaskDelayUntil(TickType_t *previous_wake, TickType_t increment);
TickType_t xTaskGetTickCount(void);
TickType_t xTaskGetTickCountFromISR(void);
void vTaskSuspend(TaskHandle_t task);
void vTaskResume(TaskHandle_t task);
void vTaskSuspendAll(void);
BaseType_t xTaskResumeAll(void);
void vTaskStartScheduler(void);
TaskHandle_t xTaskGetCurrentTaskHandle(void);
BaseType_t xTaskGetSchedulerState(void);
UBaseType_t uxTaskPriorityGet(TaskHandle_t task);
void vTaskPrioritySet(TaskHandle_t task, UBaseType_t priority);
UBaseType_t uxTaskGetStackHighWaterMark(TaskHandle_t task);
char *pcTaskGetName(TaskHandle_t task);
BaseType_t xTaskNotifyGive(TaskHandle_t task);
void vTaskNotifyGiveFromISR(TaskHandle_t task, BaseType_t *woken);
uint32_t ulTaskNotifyTake(BaseType_t clear_on_exit, TickType_t ticks);
BaseType_t xTaskNotify(TaskHandle_t task, uint32_t value, eNotifyAction action);
BaseType_t xTaskNotifyFromISR(TaskHandle_t task, uint32_t value, eNotifyAction action, BaseType_t *woken);
BaseType_t xTaskNotifyWait(uint32_t clear_on_entry, uint32_t clear_on_exit, uint32_t *value, TickType_t ticks);
QueueHandle_t xQueueCreate(UBaseType_t length, UBaseType_t item_size);
QueueHandle_t xQueueCreateStatic(UBaseType_t length, UBaseType_t item_size, uint8_t *storage, StaticQueue_t *buffer);
BaseType_t xQueueSend(QueueHandle_t queue, const void *item, TickType_t ticks);
BaseType_t xQueueSendToBack(QueueHandle_t queue, const void *item, TickType_t ticks);
BaseType_t xQueueSendToFront(QueueHandle_t queue, const void *item, TickType_t ticks);
BaseType_t xQueueSendFromISR(QueueHandle_t queue, const void *item, BaseType_t *woken);
BaseType_t xQueueSendToBackFromISR(QueueHandle_t queue, const void *item, BaseType_t *woken);
BaseType_t xQueueOverwrite(QueueHandle_t queue, const void *item);
BaseType_t xQueueOverwriteFromISR(QueueHandle_t queue, const void *item, BaseType_t *woken);
BaseType_t xQueueReceive(QueueHandle_t queue, void *buffer, TickType_t ticks);
BaseType_t xQueueReceiveFromISR(QueueHandle_t queue, void *buffer, BaseType_t *woken);
BaseType_t xQueuePeek(QueueHandle_t queue, void *buffer, TickType_t ticks);
UBaseType_t uxQueueMessagesWaiting(QueueHandle_t queue);
UBaseType_t uxQueueSpacesAvailable(QueueHandle_t queue);
BaseType_t xQueueReset(QueueHandle_t queue);
void vQueueDelete(QueueHandle_t queue);
SemaphoreHandle_t xSemaphoreCreateMutex(void);
SemaphoreHandle_t xSemaphoreCreateRecursiveMutex(void);
SemaphoreHandle_t xSemaphoreCreateBinary(void);
SemaphoreHandle_t xSemaphoreCreateCounting(UBaseType_t max_count, UBaseType_t initial_count);
SemaphoreHandle_t xSemaphoreCreateMutexStatic(StaticSemaphore_t *buffer);
SemaphoreHandle_t xSemaphoreCreateBinaryStatic(StaticSemaphore_t *buffer);
BaseType_t xSemaphoreTake(SemaphoreHandle_t semaphore, TickType_t ticks);
BaseType_t xSemaphoreGive(SemaphoreHandle_t semaphore);
BaseType_t xSemaphoreTakeRecursive(SemaphoreHandle_t semaphore, TickType_t ticks);
BaseType_t xSemaphoreGiveRecursive(SemaphoreHandle_t semaphore);
BaseType_t xSemaphoreTakeFromISR(SemaphoreHandle_t semaphore, BaseType_t *woken);
BaseType_t xSemaphoreGiveFromISR(SemaphoreHandle_t semaphore, BaseType_t *woken);
UBaseType_t uxSemaphoreGetCount(SemaphoreHandle_t semaphore);
void vSemaphoreDelete(SemaphoreHandle_t semaphore);
TimerHandle_t xTimerCreate(const char *name, TickType_t period, UBaseType_t auto_reload, void *id, TimerCallbackFunction_t callback);
BaseType_t xTimerStart(TimerHandle_t timer, TickType_t ticks);
BaseType_t xTimerStop(TimerHandle_t timer, TickType_t ticks);
BaseType_t xTimerReset(TimerHandle_t timer, TickType_t ticks);
BaseType_t xTimerChangePeriod(TimerHandle_t timer, TickType_t period, TickType_t ticks);
BaseType_t xTimerDelete(TimerHandle_t timer, TickType_t ticks);
BaseType_t xTimerStartFromISR(TimerHandle_t timer, BaseType_t *woken);
BaseType_t xTimerStopFromISR(TimerHandle_t timer, BaseType_t *woken);
BaseType_t xTimerResetFromISR(TimerHandle_t timer, BaseType_t *woken);
BaseType_t xTimerIsTimerActive(TimerHandle_t timer);
void *pvTimerGetTimerID(TimerHandle_t timer);
EventGroupHandle_t xEventGroupCreate(void);
EventBits_t xEventGroupSetBits(EventGroupHandle_t group, EventBits_t bits);
EventBits_t xEventGroupClearBits(EventGroupHandle_t group, EventBits_t bits);
EventBits_t xEventGroupGetBits(EventGroupHandle_t group);
EventBits_t xEventGroupWaitBits(EventGroupHandle_t group, EventBits_t bits, BaseType_t clear_on_exit, BaseType_t wait_for_all, TickType_t ticks);
BaseType_t xEventGroupSetBitsFromISR(EventGroupHandle_t group, EventBits_t bits, BaseType_t *woken);
void vEventGroupDelete(EventGroupHandle_t group);
StreamBufferHandle_t xStreamBufferCreate(size_t size, size_t trigger);
size_t xStreamBufferSend(StreamBufferHandle_t buffer, const void *data, size_t length, TickType_t ticks);
size_t xStreamBufferReceive(StreamBufferHandle_t buffer, void *data, size_t length, TickType_t ticks);
MessageBufferHandle_t xMessageBufferCreate(size_t size);
size_t xMessageBufferSend(MessageBufferHandle_t buffer, const void *data, size_t length, TickType_t ticks);
size_t xMessageBufferReceive(MessageBufferHandle_t buffer, void *data, size_t length, TickType_t ticks);
void *pvPortMalloc(size_t size);
void vPortFree(void *memory);
size_t xPortGetFreeHeapSize(void);
#ifdef __cplusplus
}
#endif
#endif
'''

CMSIS_OS = r'''/* Tracefold stand-in for CMSIS-RTOS (cmsis_os.h / cmsis_os2.h) without its RTOS. Declarations only. */
#ifndef TF_CMSIS_OS_H
#define TF_CMSIS_OS_H
#include <stdint.h>
#include <stddef.h>
#include "tf_freertos.h"
#ifdef __cplusplus
extern "C" {
#endif
typedef enum { osOK = 0, osError = -1, osErrorTimeout = -2, osErrorResource = -3, osErrorParameter = -4, osErrorNoMemory = -5,
               osErrorISR = -6, osEventSignal = 0x08, osEventMessage = 0x10, osEventMail = 0x20, osEventTimeout = 0x40,
               osErrorOS = 0xFF, osStatusReserved = 0x7FFFFFFF } osStatus_t;
typedef osStatus_t osStatus;
typedef enum { osPriorityIdle = -3, osPriorityLow = -2, osPriorityBelowNormal = -1, osPriorityNormal = 0, osPriorityAboveNormal = 1,
               osPriorityHigh = 2, osPriorityRealtime = 3, osPriorityError = 0x84 } osPriority;
typedef osPriority osPriority_t;
typedef void *osThreadId_t, *osThreadId, *osMutexId_t, *osMutexId, *osSemaphoreId_t, *osSemaphoreId, *osMessageQueueId_t, *osMessageQId,
             *osTimerId_t, *osTimerId, *osEventFlagsId_t, *osMailQId, *osPoolId;
typedef void (*osThreadFunc_t)(void *argument);
typedef void (*os_pthread)(void const *argument);
typedef void (*osTimerFunc_t)(void *argument);
typedef void (*os_ptimer)(void const *argument);
typedef enum { osTimerOnce = 0, osTimerPeriodic = 1 } osTimerType_t;
typedef osTimerType_t os_timer_type;
typedef struct { const char *name; uint32_t attr_bits; void *cb_mem; uint32_t cb_size; void *stack_mem; uint32_t stack_size; osPriority_t priority; uint32_t tz_module; uint32_t reserved; } osThreadAttr_t;
typedef struct { const char *name; uint32_t attr_bits; void *cb_mem; uint32_t cb_size; } osMutexAttr_t, osSemaphoreAttr_t, osTimerAttr_t, osEventFlagsAttr_t;
typedef struct { const char *name; uint32_t attr_bits; void *cb_mem; uint32_t cb_size; void *mq_mem; uint32_t mq_size; } osMessageQueueAttr_t;
typedef struct { const char *name; os_pthread pthread; osPriority tpriority; uint32_t instances; uint32_t stacksize; } osThreadDef_t;
typedef struct { const char *name; int dummy; } osMutexDef_t, osSemaphoreDef_t;
typedef struct { const char *name; os_ptimer ptimer; } osTimerDef_t;
typedef struct { const char *name; uint32_t queue_sz; uint32_t item_sz; } osMessageQDef_t;
typedef struct { osStatus status; union { uint32_t v; void *p; int32_t signals; } value; } osEvent;
#define osWaitForever 0xFFFFFFFFU
#define osFlagsWaitAny 0x00000000U
#define osFlagsWaitAll 0x00000001U
#define osFlagsNoClear 0x00000002U
#define osThreadDef(name, thread, priority, instances, stacksz) const osThreadDef_t os_thread_def_##name = { #name, (os_pthread)(thread), (priority), (instances), (stacksz) }
#define osThread(name) (&os_thread_def_##name)
#define osMutexDef(name) const osMutexDef_t os_mutex_def_##name = { #name, 0 }
#define osMutex(name) (&os_mutex_def_##name)
#define osSemaphoreDef(name) const osSemaphoreDef_t os_semaphore_def_##name = { #name, 0 }
#define osSemaphore(name) (&os_semaphore_def_##name)
#define osTimerDef(name, function) const osTimerDef_t os_timer_def_##name = { #name, (os_ptimer)(function) }
#define osTimer(name) (&os_timer_def_##name)
#define osMessageQDef(name, queue_sz, type) const osMessageQDef_t os_messageQ_def_##name = { #name, (queue_sz), sizeof(type) }
#define osMessageQ(name) (&os_messageQ_def_##name)
osStatus_t osKernelInitialize(void);
osStatus_t osKernelStart(void);
uint32_t osKernelGetTickCount(void);
uint32_t osKernelGetTickFreq(void);
uint32_t osKernelSysTick(void);
osThreadId_t osThreadNew(osThreadFunc_t function, void *argument, const osThreadAttr_t *attr);
osThreadId osThreadCreate(const osThreadDef_t *thread_def, void *argument);
osThreadId_t osThreadGetId(void);
osStatus_t osThreadTerminate(osThreadId_t thread);
osStatus_t osThreadYield(void);
void osThreadExit(void);
osStatus_t osDelay(uint32_t ticks);
osStatus_t osDelayUntil(uint32_t ticks);
osMutexId_t osMutexNew(const osMutexAttr_t *attr);
osMutexId osMutexCreate(const osMutexDef_t *mutex_def);
osStatus_t osMutexAcquire(osMutexId_t mutex, uint32_t timeout);
osStatus_t osMutexRelease(osMutexId_t mutex);
osStatus osMutexWait(osMutexId mutex, uint32_t millisec);
osSemaphoreId_t osSemaphoreNew(uint32_t max_count, uint32_t initial_count, const osSemaphoreAttr_t *attr);
osSemaphoreId osSemaphoreCreate(const osSemaphoreDef_t *semaphore_def, int32_t count);
osStatus_t osSemaphoreAcquire(osSemaphoreId_t semaphore, uint32_t timeout);
osStatus_t osSemaphoreRelease(osSemaphoreId_t semaphore);
int32_t osSemaphoreWait(osSemaphoreId semaphore, uint32_t millisec);
uint32_t osSemaphoreGetCount(osSemaphoreId_t semaphore);
osMessageQueueId_t osMessageQueueNew(uint32_t msg_count, uint32_t msg_size, const osMessageQueueAttr_t *attr);
osStatus_t osMessageQueuePut(osMessageQueueId_t queue, const void *msg, uint8_t priority, uint32_t timeout);
osStatus_t osMessageQueueGet(osMessageQueueId_t queue, void *msg, uint8_t *priority, uint32_t timeout);
uint32_t osMessageQueueGetCount(osMessageQueueId_t queue);
osMessageQId osMessageCreate(const osMessageQDef_t *queue_def, osThreadId thread_id);
osStatus osMessagePut(osMessageQId queue_id, uint32_t info, uint32_t millisec);
osEvent osMessageGet(osMessageQId queue_id, uint32_t millisec);
osTimerId_t osTimerNew(osTimerFunc_t function, osTimerType_t type, void *argument, const osTimerAttr_t *attr);
osTimerId osTimerCreate(const osTimerDef_t *timer_def, os_timer_type type, void *argument);
osStatus_t osTimerStart(osTimerId_t timer, uint32_t ticks);
osStatus_t osTimerStop(osTimerId_t timer);
osEventFlagsId_t osEventFlagsNew(const osEventFlagsAttr_t *attr);
uint32_t osEventFlagsSet(osEventFlagsId_t flags, uint32_t value);
uint32_t osEventFlagsClear(osEventFlagsId_t flags, uint32_t value);
uint32_t osEventFlagsWait(osEventFlagsId_t flags, uint32_t value, uint32_t options, uint32_t timeout);
uint32_t osThreadFlagsSet(osThreadId_t thread, uint32_t flags);
uint32_t osThreadFlagsWait(uint32_t flags, uint32_t options, uint32_t timeout);
int32_t osSignalSet(osThreadId thread_id, int32_t signals);
osEvent osSignalWait(int32_t signals, uint32_t millisec);
#ifdef __cplusplus
}
#endif
#endif
'''

ESP_IDF = {
    'esp_err.h': r'''/* Tracefold stand-in for esp_err.h (ESP-IDF). */
#ifndef TF_ESP_ERR_H
#define TF_ESP_ERR_H
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef int esp_err_t;
#define ESP_OK 0
#define ESP_FAIL -1
#define ESP_ERR_NO_MEM 0x101
#define ESP_ERR_INVALID_ARG 0x102
#define ESP_ERR_INVALID_STATE 0x103
#define ESP_ERR_INVALID_SIZE 0x104
#define ESP_ERR_NOT_FOUND 0x105
#define ESP_ERR_NOT_SUPPORTED 0x106
#define ESP_ERR_TIMEOUT 0x107
#define ESP_ERR_INVALID_RESPONSE 0x108
#define ESP_ERR_INVALID_CRC 0x109
#define ESP_ERR_INVALID_VERSION 0x10A
#define ESP_ERR_NOT_FINISHED 0x10C
#define ESP_ERR_NVS_BASE 0x1100
#define ESP_ERR_NVS_NOT_FOUND 0x1102
#define ESP_ERR_NVS_NO_FREE_PAGES 0x110d
#define ESP_ERR_NVS_NEW_VERSION_FOUND 0x1110
const char *esp_err_to_name(esp_err_t code);
void tf_esp_error_check_failed(esp_err_t rc, const char *file, int line, const char *function, const char *expression);
#define ESP_ERROR_CHECK(x) do { esp_err_t tf_rc_ = (x); if (tf_rc_ != ESP_OK) tf_esp_error_check_failed(tf_rc_, __FILE__, __LINE__, __func__, #x); } while (0)
#define ESP_ERROR_CHECK_WITHOUT_ABORT(x) (x)
#ifdef __cplusplus
}
#endif
#endif
''',
    'esp_log.h': r'''/* Tracefold stand-in for esp_log.h (ESP-IDF): log lines go to the test output. */
#ifndef TF_ESP_LOG_H
#define TF_ESP_LOG_H
#include <stdio.h>
#include <stdint.h>
typedef enum { ESP_LOG_NONE, ESP_LOG_ERROR, ESP_LOG_WARN, ESP_LOG_INFO, ESP_LOG_DEBUG, ESP_LOG_VERBOSE } esp_log_level_t;
#define TF_ESP_LOG(letter, tag, format, ...) printf(letter " (%s) " format "\n", tag, ##__VA_ARGS__)
#define ESP_LOGE(tag, format, ...) TF_ESP_LOG("E", tag, format, ##__VA_ARGS__)
#define ESP_LOGW(tag, format, ...) TF_ESP_LOG("W", tag, format, ##__VA_ARGS__)
#define ESP_LOGI(tag, format, ...) TF_ESP_LOG("I", tag, format, ##__VA_ARGS__)
#define ESP_LOGD(tag, format, ...) TF_ESP_LOG("D", tag, format, ##__VA_ARGS__)
#define ESP_LOGV(tag, format, ...) TF_ESP_LOG("V", tag, format, ##__VA_ARGS__)
#define ESP_EARLY_LOGE ESP_LOGE
#define ESP_EARLY_LOGW ESP_LOGW
#define ESP_EARLY_LOGI ESP_LOGI
#define ESP_LOG_BUFFER_HEX(tag, buffer, length) ((void)(tag), (void)(buffer), (void)(length))
#define ESP_LOG_BUFFER_HEXDUMP(tag, buffer, length, level) ((void)(tag), (void)(buffer), (void)(length), (void)(level))
#define esp_log_level_set(tag, level) ((void)(tag), (void)(level))
#endif
''',
    'esp_timer.h': r'''/* Tracefold stand-in for esp_timer.h (ESP-IDF). */
#ifndef TF_ESP_TIMER_H
#define TF_ESP_TIMER_H
#include <stdint.h>
#include "esp_err.h"
#ifdef __cplusplus
extern "C" {
#endif
typedef void *esp_timer_handle_t;
typedef void (*esp_timer_cb_t)(void *arg);
typedef enum { ESP_TIMER_TASK = 0, ESP_TIMER_ISR } esp_timer_dispatch_t;
typedef struct { esp_timer_cb_t callback; void *arg; esp_timer_dispatch_t dispatch_method; const char *name; bool skip_unhandled_events; } esp_timer_create_args_t;
int64_t esp_timer_get_time(void);
esp_err_t esp_timer_create(const esp_timer_create_args_t *args, esp_timer_handle_t *handle);
esp_err_t esp_timer_start_once(esp_timer_handle_t timer, uint64_t timeout_us);
esp_err_t esp_timer_start_periodic(esp_timer_handle_t timer, uint64_t period_us);
esp_err_t esp_timer_stop(esp_timer_handle_t timer);
esp_err_t esp_timer_delete(esp_timer_handle_t timer);
#ifdef __cplusplus
}
#endif
#endif
''',
    'esp_system.h': r'''/* Tracefold stand-in for esp_system.h (ESP-IDF). */
#ifndef TF_ESP_SYSTEM_H
#define TF_ESP_SYSTEM_H
#include <stdint.h>
#include "esp_err.h"
#ifdef __cplusplus
extern "C" {
#endif
void esp_restart(void);
uint32_t esp_get_free_heap_size(void);
uint32_t esp_get_minimum_free_heap_size(void);
uint32_t esp_random(void);
#ifdef __cplusplus
}
#endif
#endif
''',
    'gpio.h': r'''/* Tracefold stand-in for driver/gpio.h (ESP-IDF). */
#ifndef TF_ESP_GPIO_H
#define TF_ESP_GPIO_H
#include <stdint.h>
#include "esp_err.h"
#ifdef __cplusplus
extern "C" {
#endif
typedef int gpio_num_t;
@GPIO_NUMS@
#define GPIO_NUM_NC (-1)
#define GPIO_NUM_MAX 49
#define BIT64(n) (1ULL << (n))
typedef enum { GPIO_MODE_DISABLE = 0, GPIO_MODE_INPUT = 1, GPIO_MODE_OUTPUT = 2, GPIO_MODE_OUTPUT_OD = 6, GPIO_MODE_INPUT_OUTPUT_OD = 7, GPIO_MODE_INPUT_OUTPUT = 3 } gpio_mode_t;
typedef enum { GPIO_PULLUP_DISABLE = 0, GPIO_PULLUP_ENABLE = 1 } gpio_pullup_t;
typedef enum { GPIO_PULLDOWN_DISABLE = 0, GPIO_PULLDOWN_ENABLE = 1 } gpio_pulldown_t;
typedef enum { GPIO_PULLUP_ONLY, GPIO_PULLDOWN_ONLY, GPIO_PULLUP_PULLDOWN, GPIO_FLOATING } gpio_pull_mode_t;
typedef enum { GPIO_INTR_DISABLE = 0, GPIO_INTR_POSEDGE, GPIO_INTR_NEGEDGE, GPIO_INTR_ANYEDGE, GPIO_INTR_LOW_LEVEL, GPIO_INTR_HIGH_LEVEL } gpio_int_type_t;
typedef struct { uint64_t pin_bit_mask; gpio_mode_t mode; gpio_pullup_t pull_up_en; gpio_pulldown_t pull_down_en; gpio_int_type_t intr_type; } gpio_config_t;
typedef void (*gpio_isr_t)(void *arg);
esp_err_t gpio_config(const gpio_config_t *config);
esp_err_t gpio_reset_pin(gpio_num_t pin);
esp_err_t gpio_set_direction(gpio_num_t pin, gpio_mode_t mode);
esp_err_t gpio_set_level(gpio_num_t pin, uint32_t level);
int gpio_get_level(gpio_num_t pin);
esp_err_t gpio_set_pull_mode(gpio_num_t pin, gpio_pull_mode_t pull);
esp_err_t gpio_pullup_en(gpio_num_t pin);
esp_err_t gpio_pulldown_en(gpio_num_t pin);
esp_err_t gpio_set_intr_type(gpio_num_t pin, gpio_int_type_t type);
esp_err_t gpio_intr_enable(gpio_num_t pin);
esp_err_t gpio_intr_disable(gpio_num_t pin);
esp_err_t gpio_install_isr_service(int flags);
esp_err_t gpio_isr_handler_add(gpio_num_t pin, gpio_isr_t handler, void *arg);
esp_err_t gpio_isr_handler_remove(gpio_num_t pin);
#ifdef __cplusplus
}
#endif
#endif
'''.replace('@GPIO_NUMS@', '\n'.join(f'#define GPIO_NUM_{n} {n}' for n in range(49))),
    'esp_idf_version.h': '''/* Tracefold stand-in for esp_idf_version.h (ESP-IDF). The version can be changed with compiler defines. */
#pragma once
#ifndef ESP_IDF_VERSION_MAJOR
#define ESP_IDF_VERSION_MAJOR 5
#endif
#ifndef ESP_IDF_VERSION_MINOR
#define ESP_IDF_VERSION_MINOR 0
#endif
#ifndef ESP_IDF_VERSION_PATCH
#define ESP_IDF_VERSION_PATCH 0
#endif
#define ESP_IDF_VERSION_VAL(major, minor, patch) (((major) << 16) | ((minor) << 8) | (patch))
#define ESP_IDF_VERSION ESP_IDF_VERSION_VAL(ESP_IDF_VERSION_MAJOR, ESP_IDF_VERSION_MINOR, ESP_IDF_VERSION_PATCH)
''',
    'i2c.h': r'''/* Tracefold stand-in for driver/i2c.h (ESP-IDF I2C driver): every call is a fake the test controls. */
#ifndef TF_ESP_I2C_H
#define TF_ESP_I2C_H
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include "esp_err.h"
#ifdef __cplusplus
extern "C" {
#endif
typedef int i2c_port_t;
#define I2C_NUM_0 0
#define I2C_NUM_1 1
#define I2C_NUM_MAX 2
#define I2C_SCLK_SRC_FLAG_FOR_NOMAL 0
typedef enum { I2C_MODE_SLAVE = 0, I2C_MODE_MASTER, I2C_MODE_MAX } i2c_mode_t;
typedef enum { I2C_MASTER_WRITE = 0, I2C_MASTER_READ } i2c_rw_t;
typedef enum { I2C_MASTER_ACK = 0, I2C_MASTER_NACK = 1, I2C_MASTER_LAST_NACK = 2, I2C_MASTER_ACK_MAX } i2c_ack_type_t;
typedef struct {
    i2c_mode_t mode; int sda_io_num; int scl_io_num; bool sda_pullup_en; bool scl_pullup_en;
    union { struct { uint32_t clk_speed; } master; struct { uint8_t addr_10bit_en; uint16_t slave_addr; uint32_t maximum_speed; } slave; };
    uint32_t clk_flags;
} i2c_config_t;
typedef void *i2c_cmd_handle_t;
esp_err_t i2c_param_config(i2c_port_t port, const i2c_config_t *config);
esp_err_t i2c_driver_install(i2c_port_t port, i2c_mode_t mode, size_t slv_rx_buf_len, size_t slv_tx_buf_len, int intr_alloc_flags);
esp_err_t i2c_driver_delete(i2c_port_t port);
i2c_cmd_handle_t i2c_cmd_link_create(void);
void i2c_cmd_link_delete(i2c_cmd_handle_t cmd);
esp_err_t i2c_master_start(i2c_cmd_handle_t cmd);
esp_err_t i2c_master_write_byte(i2c_cmd_handle_t cmd, uint8_t data, bool ack_en);
esp_err_t i2c_master_write(i2c_cmd_handle_t cmd, const uint8_t *data, size_t data_len, bool ack_en);
esp_err_t i2c_master_read_byte(i2c_cmd_handle_t cmd, uint8_t *data, i2c_ack_type_t ack);
esp_err_t i2c_master_read(i2c_cmd_handle_t cmd, uint8_t *data, size_t data_len, i2c_ack_type_t ack);
esp_err_t i2c_master_stop(i2c_cmd_handle_t cmd);
esp_err_t i2c_master_cmd_begin(i2c_port_t port, i2c_cmd_handle_t cmd, uint32_t ticks_to_wait);
esp_err_t i2c_master_write_to_device(i2c_port_t port, uint8_t address, const uint8_t *write_buffer, size_t write_size, uint32_t ticks_to_wait);
esp_err_t i2c_master_read_from_device(i2c_port_t port, uint8_t address, uint8_t *read_buffer, size_t read_size, uint32_t ticks_to_wait);
esp_err_t i2c_master_write_read_device(i2c_port_t port, uint8_t address, const uint8_t *write_buffer, size_t write_size,
                                       uint8_t *read_buffer, size_t read_size, uint32_t ticks_to_wait);
#ifdef __cplusplus
}
#endif
#endif
''',
    'spi_master.h': r'''/* Tracefold stand-in for driver/spi_master.h (ESP-IDF SPI master driver): every call is a fake the test controls. */
#ifndef TF_ESP_SPI_MASTER_H
#define TF_ESP_SPI_MASTER_H
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include "esp_err.h"
#ifdef __cplusplus
extern "C" {
#endif
typedef enum { SPI1_HOST = 0, SPI2_HOST = 1, SPI3_HOST = 2, SPI_HOST_MAX } spi_host_device_t;
#define HSPI_HOST SPI2_HOST
#define VSPI_HOST SPI3_HOST
#define SPI_DMA_DISABLED 0
#define SPI_DMA_CH1 1
#define SPI_DMA_CH2 2
#define SPI_DMA_CH_AUTO 3
#define SPICOMMON_BUSFLAG_MASTER (1u << 0)
#define SPI_DEVICE_HALFDUPLEX (1u << 4)
#define SPI_DEVICE_NO_DUMMY (1u << 6)
#define SPI_TRANS_USE_RXDATA (1u << 2)
#define SPI_TRANS_USE_TXDATA (1u << 3)
typedef struct {
    int mosi_io_num; int miso_io_num; int sclk_io_num; int quadwp_io_num; int quadhd_io_num;
    int data4_io_num; int data5_io_num; int data6_io_num; int data7_io_num; int max_transfer_sz; uint32_t flags; int intr_flags;
} spi_bus_config_t;
struct spi_transaction_t;
typedef void (*transaction_cb_t)(struct spi_transaction_t *trans);
typedef struct {
    uint8_t command_bits; uint8_t address_bits; uint8_t dummy_bits; uint8_t mode; uint16_t duty_cycle_pos;
    uint16_t cs_ena_pretrans; uint8_t cs_ena_posttrans; int clock_speed_hz; int input_delay_ns; int spics_io_num;
    uint32_t flags; int queue_size; transaction_cb_t pre_cb; transaction_cb_t post_cb;
} spi_device_interface_config_t;
struct spi_transaction_t {
    uint32_t flags; uint16_t cmd; uint64_t addr; size_t length; size_t rxlength; void *user;
    union { const void *tx_buffer; uint8_t tx_data[4]; };
    union { void *rx_buffer; uint8_t rx_data[4]; };
};
typedef struct spi_transaction_t spi_transaction_t;
typedef struct spi_device_t *spi_device_handle_t;
esp_err_t spi_bus_initialize(spi_host_device_t host, const spi_bus_config_t *bus_config, int dma_chan);
esp_err_t spi_bus_free(spi_host_device_t host);
esp_err_t spi_bus_add_device(spi_host_device_t host, const spi_device_interface_config_t *dev_config, spi_device_handle_t *handle);
esp_err_t spi_bus_remove_device(spi_device_handle_t handle);
esp_err_t spi_device_transmit(spi_device_handle_t handle, spi_transaction_t *trans_desc);
esp_err_t spi_device_polling_transmit(spi_device_handle_t handle, spi_transaction_t *trans_desc);
esp_err_t spi_device_queue_trans(spi_device_handle_t handle, spi_transaction_t *trans_desc, uint32_t ticks_to_wait);
esp_err_t spi_device_get_trans_result(spi_device_handle_t handle, spi_transaction_t **trans_desc, uint32_t ticks_to_wait);
esp_err_t spi_device_acquire_bus(spi_device_handle_t device, uint32_t wait);
void spi_device_release_bus(spi_device_handle_t dev);
#ifdef __cplusplus
}
#endif
#endif
''',
    'esp_rom_sys.h': '/* Tracefold stand-in for esp_rom_sys.h (ESP-IDF). */\n#pragma once\n#include <stdint.h>\n#ifdef __cplusplus\nextern "C" {\n#endif\n'
                     'void esp_rom_delay_us(uint32_t us);\nint esp_rom_printf(const char *format, ...);\n#ifdef __cplusplus\n}\n#endif\n',
    'ets_sys.h': '/* Tracefold stand-in for rom/ets_sys.h (ESP-IDF). */\n#pragma once\n#include <stdint.h>\n#ifdef __cplusplus\nextern "C" {\n#endif\n'
                 'void ets_delay_us(uint32_t us);\nint ets_printf(const char *format, ...);\n#ifdef __cplusplus\n}\n#endif\n',
}
FREERTOS_NAMES = {'FreeRTOS.h', 'task.h', 'queue.h', 'semphr.h', 'timers.h', 'event_groups.h', 'stream_buffer.h', 'message_buffer.h', 'portmacro.h',
                  'projdefs.h', 'portable.h', 'list.h', 'croutine.h'}
EMPTY_TYPES = '#include <stdint.h>\n#include <stdbool.h>\n#include <stddef.h>\n'


def rtos_or_sdk(header, family):
    """FreeRTOS, CMSIS-RTOS and common ESP-IDF headers. FreeRTOS's short names (task.h, queue.h) are used only when they
    are included as RTOS headers (freertos/ prefix) or when the project includes FreeRTOS.h by that name too."""
    name = header.rsplit('/', 1)[-1]
    folder = header.rsplit('/', 1)[0].lower() if '/' in header else ''
    if name == 'FreeRTOS.h' or (name in FREERTOS_NAMES and folder.endswith('freertos')):
        return '/* Tracefold stand-in: ' + header + ' (FreeRTOS). */\n#pragma once\n#include "tf_freertos.h"\n'
    if name in ('cmsis_os.h', 'cmsis_os2.h'):
        return '/* Tracefold stand-in: ' + header + ' (CMSIS-RTOS). */\n#pragma once\n#include "tf_cmsis_os.h"\n'
    if family == 'esp32' or name.startswith('esp_') or folder in ('driver', 'rom'):
        # gpio.h, i2c.h and spi_master.h are common names on other chips too: only ESP32 projects get ESP-IDF's.
        if name in ESP_IDF and (name not in ESP_DRIVERS or family == 'esp32'):
            return ESP_IDF[name]
    return None


ESP_DRIVERS = {'gpio.h', 'i2c.h', 'spi_master.h'}
